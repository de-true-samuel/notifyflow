"""Failure Scenario A: Channel fault isolation, DLQ, and admin replay (T-32, FR-10/14/15/16)."""

from __future__ import annotations

import asyncio
import importlib.util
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
    WebhookEndpoint,
)
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app
from notifyflow.notifications.rules import RuleEngine
from notifyflow.notifications.scheduler import promote_due_notifications
from notifyflow.providers.email import MockEmailProvider
from notifyflow.providers.sms import MockSmsProvider
from notifyflow.reliability.dlq import DLQ_STREAM
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import StreamMessage
from notifyflow.workers.delivery_worker import build_default_provider, process_delivery
from notifyflow.workers.event_worker import handle_event_message

SINK_SCRIPT = Path("scripts/webhook_sink.py")


def _load_sink_app() -> Any:
    spec = importlib.util.spec_from_file_location("webhook_sink_f_a", SINK_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.create_sink_app()


@asynccontextmanager
async def _run_sink() -> AsyncIterator[str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(_load_sink_app(), host="127.0.0.1", port=port))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            await asyncio.sleep(0.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task
        sock.close()


async def _read_dlq(redis_client: Any, ntf_id: str) -> list[dict[str, str]]:
    entries = await redis_client.xrange(DLQ_STREAM, "-", "+", count=500)
    matches: list[dict[str, str]] = []
    for _, fields in entries:
        decoded = {str(k): str(v) for k, v in fields.items()}
        if decoded.get("notification_id") == ntf_id:
            matches.append(decoded)
    return matches


@pytest.mark.failure
async def test_scenario_a_channel_isolation_dlq_and_admin_retry() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    evt_id = generate_id("evt")
    user_id = f"usr_sc_a_{evt_id[-6:]}"
    webhook_ids: list[str] = []
    key_ids: list[str] = []

    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
        admin_meta, admin_key = await create_api_key_record(
            factory, name="t32-a-admin", scopes=["admin"]
        )
        prod_meta, prod_key = await create_api_key_record(
            factory, name="t32-a-prod", scopes=["producer"]
        )
        assert admin_key and prod_key
        key_ids.extend([admin_meta.id, prod_meta.id])

        async with _run_sink() as sink_url:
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
                            "order_id": f"ord_{evt_id[-6:]}",
                            "payment_id": f"pay_{evt_id[-6:]}",
                            "amount": 100,
                            "currency": "USD",
                            "recipient": {"email": "ok@example.com", "phone": "+15550001111"},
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
                    rows = {
                        n.channel: n
                        for n in (
                            await session.execute(
                                select(Notification).where(Notification.event_id == evt_id)
                            )
                        )
                        .scalars()
                        .all()
                    }
                    assert set(rows.keys()) == {"email", "sms", "webhook"}
                    rows["webhook"].max_attempts = 2
                    email_id = rows["email"].id
                    sms_id = rows["sms"].id
                    whk_id = rows["webhook"].id

                # Email and SMS succeed unaffected by webhook 503 outage
                assert (
                    await process_delivery(
                        factory,
                        email_id,
                        provider=MockEmailProvider(),
                        preference_policy="allow_transactional",
                    )
                ).outcome == "delivered"
                assert (
                    await process_delivery(
                        factory,
                        sms_id,
                        provider=MockSmsProvider(),
                        preference_policy="allow_transactional",
                    )
                ).outcome == "delivered"

                wh_provider = build_default_provider("webhook", settings)
                # Webhook attempt 1 -> RETRYING -> scheduler promotes when due
                out1 = await process_delivery(
                    factory,
                    whk_id,
                    provider=wh_provider,
                    preference_policy="allow_transactional",
                    redis_client=redis_client,
                    webhook_encryption_key=settings.webhook_secret_encryption_key,
                    retry_base_delay=0.1,
                    retry_jitter_enabled=False,
                )
                assert out1.outcome == "retrying"

                await promote_due_notifications(
                    factory,
                    batch_size=20,
                    now=utc_now().replace(year=2099),
                )
                # Webhook attempt 2 -> DEAD_LETTER + DLQ
                out2 = await process_delivery(
                    factory,
                    whk_id,
                    provider=wh_provider,
                    preference_policy="allow_transactional",
                    redis_client=redis_client,
                    webhook_encryption_key=settings.webhook_secret_encryption_key,
                    retry_base_delay=0.1,
                    retry_jitter_enabled=False,
                )
                assert out2.outcome == "dead_letter"
                assert len(await _read_dlq(redis_client, whk_id)) == 1

                # Recover sink to 200 -> admin replays DLQ notification -> DELIVERED
                async with httpx2.AsyncClient(timeout=5.0) as http:
                    await http.post(
                        f"{sink_url}/admin/mode",
                        json={"status": 200, "signing_secret": signing_secret},
                    )
                replay_resp = await api.post(
                    f"/notifications/{whk_id}/retry",
                    headers={"X-API-Key": admin_key},
                )
                assert replay_resp.status_code == 202
                out3 = await process_delivery(
                    factory,
                    whk_id,
                    provider=wh_provider,
                    preference_policy="allow_transactional",
                    redis_client=redis_client,
                    webhook_encryption_key=settings.webhook_secret_encryption_key,
                )
                assert out3.outcome == "delivered"

                async with factory() as session:
                    attempts = list(
                        (
                            await session.execute(
                                select(DeliveryAttempt)
                                .where(DeliveryAttempt.notification_id == whk_id)
                                .order_by(DeliveryAttempt.attempt_number.asc())
                            )
                        )
                        .scalars()
                        .all()
                    )
                    assert [a.attempt_number for a in attempts] == [1, 2, 3]
                    assert [a.status for a in attempts] == ["FAILED", "FAILED", "SUCCESS"]
    finally:
        async with factory() as session, session.begin():
            await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id == evt_id))
            await session.execute(delete(Notification).where(Notification.event_id == evt_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
            if webhook_ids:
                await session.execute(
                    delete(WebhookEndpoint).where(WebhookEndpoint.id.in_(webhook_ids))
                )
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
        await redis_client.aclose()
        await engine.dispose()
