"""Integration tests for Prometheus /metrics and /admin/* APIs (T-30a, FR-20, FR-22)."""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, DeliveryAttempt, Event, Notification, OutboxEvent
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _create_keys() -> tuple[str, str, str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        admin_meta, admin_raw = await create_api_key_record(
            factory, name="t30a-admin", scopes=["admin"]
        )
        prod_meta, prod_raw = await create_api_key_record(
            factory, name="t30a-prod", scopes=["producer"]
        )
        assert admin_raw is not None and prod_raw is not None
        return admin_meta.id, admin_raw, prod_meta.id, prod_raw
    finally:
        await engine.dispose()


async def _cleanup(event_ids: list[str], outbox_ids: list[str], key_ids: list[str]) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if event_ids:
                await session.execute(
                    delete(Notification).where(Notification.event_id.in_(event_ids))
                )
                await session.execute(delete(Event).where(Event.id.in_(event_ids)))
            if outbox_ids:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.id.in_(outbox_ids)))
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.unit
def test_admin_route_has_no_db_or_redis_imports() -> None:
    admin_route = Path("src/notifyflow/api/routes/admin.py")
    assert admin_route.exists(), "admin.py route file must exist"
    tree = ast.parse(admin_route.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("sqlalchemy", "redis", "asyncpg"))
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("sqlalchemy", "redis", "asyncpg"))


@pytest.mark.integration
async def test_metrics_endpoint_exposes_all_fr22_metrics() -> None:
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        resp = await client.get("/metrics")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]
        body = resp.text

    expected_metrics = (
        "events_received_total",
        "notifications_created_total",
        "notifications_delivered_total",
        "notifications_failed_total",
        "notifications_retried_total",
        "notifications_dlq_total",
        "delivery_latency_seconds",
        "queue_latency_seconds",
        "provider_requests_total",
    )
    for name in expected_metrics:
        assert name in body, f"Missing Prometheus metric: {name}"


@pytest.mark.integration
async def test_admin_endpoints_enforce_scope_and_return_operational_data() -> None:
    admin_id, admin_key, prod_id, prod_key = await _create_keys()
    evt_id = generate_id("evt")
    ntf_email_id = generate_id("ntf")
    ntf_sms_id = generate_id("ntf")
    out_id = generate_id("out")
    now = utc_now()

    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                Event(
                    id=evt_id,
                    event_type="order.created",
                    source="order-service",
                    subject_id="usr_t30a",
                    payload={"order_id": "ord_30a"},
                    payload_hash="d" * 64,
                    occurred_at=now,
                    status="PROCESSED",
                    created_at=now,
                    processed_at=now,
                )
            )
            await session.flush()
            session.add(
                Notification(
                    id=ntf_email_id,
                    event_id=evt_id,
                    user_id="usr_t30a",
                    channel="email",
                    category="transactional",
                    recipient="a@example.com",
                    idempotency_key=f"{evt_id}:email:usr_t30a",
                    status="DEAD_LETTER",
                    status_reason="max_attempts_exhausted",
                    attempt_count=5,
                    max_attempts=5,
                    last_error="SMTP timeout",
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                Notification(
                    id=ntf_sms_id,
                    event_id=evt_id,
                    user_id="usr_t30a",
                    channel="sms",
                    category="transactional",
                    recipient="+15551234567",
                    idempotency_key=f"{evt_id}:sms:usr_t30a",
                    status="DEAD_LETTER",
                    status_reason="bad_request",
                    attempt_count=1,
                    max_attempts=5,
                    last_error="Invalid number",
                    created_at=now - timedelta(hours=2),
                    updated_at=now - timedelta(hours=2),
                )
            )
            await session.flush()
            session.add(
                DeliveryAttempt(
                    id=generate_id("att"),
                    notification_id=ntf_email_id,
                    attempt_number=1,
                    provider="smtp",
                    idempotency_key=ntf_email_id,
                    status="FAILED",
                    response_code=503,
                    latency_ms=120,
                    error="SMTP 503",
                    started_at=now,
                    completed_at=now,
                )
            )
            session.add(
                OutboxEvent(
                    id=out_id,
                    stream_name="events:ingest",
                    message_type="event.ingested",
                    entity_id=evt_id,
                    payload={"event_id": evt_id},
                    created_at=now,
                    published_at=None,
                )
            )

        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            for path in (
                "/admin/queues",
                "/admin/workers",
                "/admin/failed-deliveries",
                "/admin/providers",
            ):
                unauth = await client.get(path)
                assert unauth.status_code == 401
                forbidden = await client.get(path, headers={"X-API-Key": prod_key})
                assert forbidden.status_code == 403

            # /admin/queues
            q_resp = await client.get("/admin/queues", headers={"X-API-Key": admin_key})
            assert q_resp.status_code == 200
            q_data = q_resp.json()
            assert q_data["outbox_unpublished_count"] >= 1
            assert "dlq_depth" in q_data
            stream_names = {s["stream"] for s in q_data["streams"]}
            assert {"events:ingest", "notifications:email", "notifications:webhook"} <= stream_names

            # /admin/workers
            w_resp = await client.get("/admin/workers", headers={"X-API-Key": admin_key})
            assert w_resp.status_code == 200
            assert isinstance(w_resp.json()["workers"], list)

            # /admin/failed-deliveries with filters
            f_all = await client.get(
                "/admin/failed-deliveries",
                params={"event_id": evt_id},
                headers={"X-API-Key": admin_key},
            )
            assert f_all.status_code == 200
            assert f_all.json()["total"] == 2

            f_email = await client.get(
                "/admin/failed-deliveries",
                params={"event_id": evt_id, "channel": "email"},
                headers={"X-API-Key": admin_key},
            )
            assert f_email.status_code == 200
            assert f_email.json()["total"] == 1
            assert f_email.json()["items"][0]["id"] == ntf_email_id

            since_iso = (now - timedelta(minutes=30)).isoformat()
            f_since = await client.get(
                "/admin/failed-deliveries",
                params={"event_id": evt_id, "since": since_iso},
                headers={"X-API-Key": admin_key},
            )
            assert f_since.status_code == 200
            assert f_since.json()["total"] == 1

            # /admin/providers
            p_resp = await client.get("/admin/providers", headers={"X-API-Key": admin_key})
            assert p_resp.status_code == 200
            providers = p_resp.json()["providers"]
            assert len(providers) >= 1
            channels = {p["channel"] for p in providers}
            assert {"email", "sms", "push", "webhook"} <= channels
    finally:
        await engine.dispose()
        await _cleanup(event_ids=[evt_id], outbox_ids=[out_id], key_ids=[admin_id, prod_id])
