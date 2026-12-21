"""End-to-end integration tests for webhook delivery & dev webhook-sink (T-25, FR-11, FR-16)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import socket
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import (
    ApiKey,
    DeliveryAttempt,
    Event,
    Notification,
    OutboxEvent,
    WebhookEndpoint,
)
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch
from notifyflow.main import create_app
from notifyflow.notifications.rules import RuleEngine
from notifyflow.reliability.dlq import DLQ_STREAM
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import StreamMessage
from notifyflow.workers.delivery_worker import build_default_provider, process_delivery
from notifyflow.workers.event_worker import handle_event_message

SINK_SCRIPT = Path("scripts/webhook_sink.py")


def _load_sink_app(signing_secret: str = "") -> Any:
    """Load the FastAPI app from ``scripts/webhook_sink.py``."""
    spec = importlib.util.spec_from_file_location("webhook_sink", SINK_SCRIPT)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Missing webhook sink script: {SINK_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.create_sink_app(signing_secret=signing_secret)


@asynccontextmanager
async def _run_sink_server(signing_secret: str = "") -> AsyncIterator[str]:
    """Start the local webhook-sink FastAPI app on an ephemeral 127.0.0.1 port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    app = _load_sink_app(signing_secret=signing_secret)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                raise RuntimeError("webhook-sink server exited before starting")
            await asyncio.sleep(0.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        sock.close()


async def _create_api_keys() -> tuple[str, str, str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        admin_meta, admin_raw = await create_api_key_record(
            factory, name="t25-admin", scopes=["admin"]
        )
        prod_meta, prod_raw = await create_api_key_record(
            factory, name="t25-prod", scopes=["producer"]
        )
        assert admin_raw is not None and prod_raw is not None
        return admin_meta.id, admin_raw, prod_meta.id, prod_raw
    finally:
        await engine.dispose()


async def _cleanup(
    *,
    event_ids: list[str],
    webhook_ids: list[str],
    key_ids: list[str],
) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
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
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


async def _read_stream(
    redis_client: Any,
    stream: str,
    count: int = 500,
) -> list[tuple[str, dict[str, str]]]:
    entries = await redis_client.xrange(stream, "-", "+", count=count)
    return [
        (str(msg_id), {str(k): str(v) for k, v in fields.items()}) for msg_id, fields in entries
    ]


@pytest.mark.integration
async def test_e2e_webhook_delivery_verifies_signature_and_headers() -> None:
    settings = get_settings()
    assert settings.webhook_secret_encryption_key, "WEBHOOK_SECRET_ENCRYPTION_KEY must be set"

    admin_id, admin_key, prod_id, prod_key = await _create_api_keys()
    evt_id = generate_id("evt")
    user_id = f"usr_t25_{evt_id[-6:]}"
    webhook_ids: list[str] = []
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)

    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        async with _run_sink_server() as sink_url:
            app = create_app()
            async with (
                app.router.lifespan_context(app),
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api,
            ):
                wh_resp = await api.post(
                    "/webhooks",
                    json={
                        "url": f"{sink_url}/webhook",
                        "user_id": user_id,
                        "event_types": ["payment.completed"],
                        "rate_limit_per_min": 60,
                    },
                    headers={"X-API-Key": admin_key},
                )
                assert wh_resp.status_code == 201, wh_resp.text
                wh_data = wh_resp.json()
                webhook_id = wh_data["id"]
                signing_secret = wh_data["signing_secret"]
                webhook_ids.append(webhook_id)

                async with httpx2.AsyncClient(timeout=5.0) as http:
                    mode_resp = await http.post(
                        f"{sink_url}/admin/mode",
                        json={"status": 200, "signing_secret": signing_secret},
                    )
                    assert mode_resp.status_code == 200

                ev_resp = await api.post(
                    "/events",
                    json={
                        "event_id": evt_id,
                        "event_type": "payment.completed",
                        "source": "payment-service",
                        "subject_id": user_id,
                        "payload": {
                            "payment_id": f"pay_{evt_id[-6:]}",
                            "amount": 42,
                            "currency": "USD",
                        },
                    },
                    headers={"X-API-Key": prod_key},
                )
                assert ev_resp.status_code == 202, ev_resp.text

            await relay_outbox_batch(factory, redis_client, batch_size=50, stream_maxlen=10000)
            await handle_event_message(
                StreamMessage(message_id="1-0", fields={"event_id": evt_id}),
                session_factory=factory,
                rule_engine=rule_engine,
                preference_policy="allow_transactional",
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

            provider = build_default_provider("webhook", settings)
            outcome = await process_delivery(
                factory,
                ntf.id,
                provider=provider,
                preference_policy="allow_transactional",
                redis_client=redis_client,
                webhook_encryption_key=settings.webhook_secret_encryption_key,
            )
            assert outcome.outcome == "delivered"
            assert outcome.response_code == 200

            async with httpx2.AsyncClient(timeout=5.0) as http:
                received_resp = await http.get(f"{sink_url}/admin/received")
                assert received_resp.status_code == 200
                received = received_resp.json()["items"]

            assert len(received) == 1
            item = received[0]
            assert item["signature_valid"] is True
            hdrs = {k.lower(): v for k, v in item["headers"].items()}
            assert hdrs["x-event-id"] == evt_id
            assert hdrs["x-webhook-id"] == webhook_id
            assert hdrs["x-notification-id"] == ntf.id
            assert hdrs["idempotency-key"] == ntf.id
            assert hdrs["x-signature"].startswith("v1=")
            assert hdrs["x-timestamp"].isdigit()
            assert hdrs["content-type"] == "application/json"

            body = json.loads(item["raw_body"])
            assert body["event_id"] == evt_id
            assert body["event_type"] == "payment.completed"
            assert "occurred_at" in body
            assert body["payload"]["amount"] == 42

            async with factory() as session:
                refreshed = await session.get(Notification, ntf.id)
                assert refreshed is not None
                assert refreshed.status == "DELIVERED"
                assert refreshed.attempt_count == 1
                attempts = list(
                    (
                        await session.execute(
                            select(DeliveryAttempt).where(DeliveryAttempt.notification_id == ntf.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(attempts) == 1
                assert attempts[0].status == "SUCCESS"
                assert attempts[0].response_code == 200
    finally:
        await redis_client.aclose()
        await engine.dispose()
        await _cleanup(
            event_ids=[evt_id],
            webhook_ids=webhook_ids,
            key_ids=[admin_id, prod_id],
        )


@pytest.mark.integration
async def test_e2e_webhook_503_retries_then_dead_letters_to_dlq() -> None:
    settings = get_settings()
    admin_id, admin_key, prod_id, prod_key = await _create_api_keys()
    evt_id = generate_id("evt")
    user_id = f"usr_t25_503_{evt_id[-6:]}"
    webhook_ids: list[str] = []
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)

    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        async with _run_sink_server() as sink_url:
            app = create_app()
            async with (
                app.router.lifespan_context(app),
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api,
            ):
                wh_resp = await api.post(
                    "/webhooks",
                    json={
                        "url": f"{sink_url}/webhook",
                        "user_id": user_id,
                        "event_types": ["payment.completed"],
                    },
                    headers={"X-API-Key": admin_key},
                )
                assert wh_resp.status_code == 201
                webhook_id = wh_resp.json()["id"]
                signing_secret = wh_resp.json()["signing_secret"]
                webhook_ids.append(webhook_id)

                async with httpx2.AsyncClient(timeout=5.0) as http:
                    await http.post(
                        f"{sink_url}/admin/mode",
                        json={"status": 503, "signing_secret": signing_secret},
                    )

                ev_resp = await api.post(
                    "/events",
                    json={
                        "event_id": evt_id,
                        "event_type": "payment.completed",
                        "source": "payment-service",
                        "subject_id": user_id,
                        "payload": {
                            "payment_id": f"pay_{evt_id[-6:]}",
                            "amount": 99,
                            "currency": "USD",
                        },
                    },
                    headers={"X-API-Key": prod_key},
                )
                assert ev_resp.status_code == 202

            await handle_event_message(
                StreamMessage(message_id="1-0", fields={"event_id": evt_id}),
                session_factory=factory,
                rule_engine=rule_engine,
                preference_policy="allow_transactional",
            )

            async with factory() as session, session.begin():
                ntf = (
                    await session.execute(
                        select(Notification).where(
                            Notification.event_id == evt_id,
                            Notification.channel == "webhook",
                        )
                    )
                ).scalar_one()
                ntf.max_attempts = 2
                ntf_id = ntf.id

            provider = build_default_provider("webhook", settings)

            # Attempt 1 -> RETRYING with next_retry_at
            out1 = await process_delivery(
                factory,
                ntf_id,
                provider=provider,
                preference_policy="allow_transactional",
                redis_client=redis_client,
                webhook_encryption_key=settings.webhook_secret_encryption_key,
                retry_base_delay=1.0,
                retry_jitter_enabled=False,
            )
            assert out1.outcome == "retrying"
            assert out1.response_code == 503

            async with factory() as session, session.begin():
                mid = await session.get(Notification, ntf_id)
                assert mid is not None
                assert mid.status == "RETRYING"
                assert mid.next_retry_at is not None
                assert mid.attempt_count == 1
                # Simulate scheduler (T-28) re-queueing the due retry
                mid.status = "QUEUED"
                mid.next_retry_at = None

            # Attempt 2 (exhausted) -> DEAD_LETTER + notifications:dlq
            out2 = await process_delivery(
                factory,
                ntf_id,
                provider=provider,
                preference_policy="allow_transactional",
                redis_client=redis_client,
                webhook_encryption_key=settings.webhook_secret_encryption_key,
                retry_base_delay=1.0,
                retry_jitter_enabled=False,
            )
            assert out2.outcome == "dead_letter"
            assert out2.response_code == 503

            async with factory() as session:
                final = await session.get(Notification, ntf_id)
                assert final is not None
                assert final.status == "DEAD_LETTER"
                assert final.status_reason == "max_attempts_exhausted"
                assert final.attempt_count == 2

            dlq_entries = await _read_stream(redis_client, DLQ_STREAM)
            matching = [f for _, f in dlq_entries if f.get("notification_id") == ntf_id]
            assert len(matching) == 1
            assert matching[0]["reason"] == "max_attempts_exhausted"
    finally:
        await redis_client.aclose()
        await engine.dispose()
        await _cleanup(
            event_ids=[evt_id],
            webhook_ids=webhook_ids,
            key_ids=[admin_id, prod_id],
        )


@pytest.mark.integration
async def test_e2e_webhook_deactivated_before_delivery_cancels_cleanly() -> None:
    settings = get_settings()
    admin_id, admin_key, prod_id, prod_key = await _create_api_keys()
    evt_id = generate_id("evt")
    user_id = f"usr_t25_off_{evt_id[-6:]}"
    webhook_ids: list[str] = []
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)

    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        async with _run_sink_server() as sink_url:
            app = create_app()
            async with (
                app.router.lifespan_context(app),
                AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as api,
            ):
                wh_resp = await api.post(
                    "/webhooks",
                    json={
                        "url": f"{sink_url}/webhook",
                        "user_id": user_id,
                        "event_types": ["payment.completed"],
                    },
                    headers={"X-API-Key": admin_key},
                )
                assert wh_resp.status_code == 201
                webhook_id = wh_resp.json()["id"]
                webhook_ids.append(webhook_id)

                ev_resp = await api.post(
                    "/events",
                    json={
                        "event_id": evt_id,
                        "event_type": "payment.completed",
                        "source": "payment-service",
                        "subject_id": user_id,
                        "payload": {
                            "payment_id": f"pay_{evt_id[-6:]}",
                            "amount": 10,
                            "currency": "USD",
                        },
                    },
                    headers={"X-API-Key": prod_key},
                )
                assert ev_resp.status_code == 202

                await handle_event_message(
                    StreamMessage(message_id="1-0", fields={"event_id": evt_id}),
                    session_factory=factory,
                    rule_engine=rule_engine,
                    preference_policy="allow_transactional",
                )

                # Deactivate endpoint after fan-out, before delivery
                del_resp = await api.delete(
                    f"/webhooks/{webhook_id}",
                    headers={"X-API-Key": admin_key},
                )
                assert del_resp.status_code == 204

            async with factory() as session:
                ntf = (
                    await session.execute(
                        select(Notification).where(
                            Notification.event_id == evt_id,
                            Notification.channel == "webhook",
                        )
                    )
                ).scalar_one()

            provider = build_default_provider("webhook", settings)
            outcome = await process_delivery(
                factory,
                ntf.id,
                provider=provider,
                preference_policy="allow_transactional",
                redis_client=redis_client,
                webhook_encryption_key=settings.webhook_secret_encryption_key,
            )
            assert outcome.outcome == "cancelled"

            async with factory() as session:
                final = await session.get(Notification, ntf.id)
                assert final is not None
                assert final.status == "CANCELLED"
                assert final.status_reason == "webhook_endpoint_inactive"

            async with httpx2.AsyncClient(timeout=5.0) as http:
                received = (await http.get(f"{sink_url}/admin/received")).json()["items"]
            assert received == []
    finally:
        await redis_client.aclose()
        await engine.dispose()
        await _cleanup(
            event_ids=[evt_id],
            webhook_ids=webhook_ids,
            key_ids=[admin_id, prod_id],
        )
