"""Integration tests for HttpWebhookProvider and webhook fan-out (T-24, FR-12, FR-16, NFR-6)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent, WebhookEndpoint
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.processor import process_event
from notifyflow.notifications.rules import RuleEngine
from notifyflow.providers.base import DeliveryRequest, WebhookDispatcher
from notifyflow.providers.webhook import HttpWebhookProvider
from notifyflow.reliability.webhook_signing import verify_webhook_signature
from notifyflow.templates.seed import seed_default_templates


def _make_request(url: str = "https://merchant.example/webhooks/order") -> DeliveryRequest:
    body = json.dumps({"event": "payment.completed", "data": {"order_id": "ord_1"}})
    return DeliveryRequest(
        notification_id="ntf_whk_1",
        event_id="evt_whk_1",
        channel="webhook",
        recipient=url,
        subject=None,
        body=body,
        idempotency_key="ntf_whk_1",
        metadata={
            "webhook_endpoint_id": "whk_123",
            "signing_secret": "whsec_test_123",
        },
    )


@pytest.mark.integration
async def test_http_webhook_provider_sends_all_signed_headers() -> None:
    captured: list[httpx2.Request] = []

    def _handler(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(200, text="ok")

    transport = httpx2.MockTransport(_handler)
    provider = HttpWebhookProvider(
        app_env="production",
        allowed_private_hosts=frozenset(),
        timeout_seconds=5.0,
        transport=transport,
        dns_resolver=lambda _host: ["93.184.216.34"],
    )
    assert isinstance(provider, WebhookDispatcher)

    req = _make_request()
    result = await provider.send(req)

    assert result.ok is True
    assert result.provider == "http_webhook"
    assert result.response_code == 200
    assert len(captured) == 1

    sent = captured[0]
    assert sent.headers["x-event-id"] == "evt_whk_1"
    assert sent.headers["x-webhook-id"] == "whk_123"
    assert sent.headers["x-notification-id"] == "ntf_whk_1"
    assert sent.headers["idempotency-key"] == "ntf_whk_1"
    assert sent.headers["content-type"].startswith("application/json")
    assert verify_webhook_signature(
        "whsec_test_123",
        sent.content,
        timestamp_header=sent.headers["x-timestamp"],
        signature_header=sent.headers["x-signature"],
    )


@pytest.mark.integration
async def test_http_webhook_provider_blocks_ssrf_and_redirects_and_classifies_statuses() -> None:
    called = 0

    def _redirect_handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called += 1
        return httpx2.Response(302, headers={"Location": "http://169.254.169.254/"})

    # 1. Send-time SSRF block never calls transport
    ssrf_provider = HttpWebhookProvider(
        app_env="production",
        allowed_private_hosts=frozenset(),
        transport=httpx2.MockTransport(_redirect_handler),
        dns_resolver=lambda _host: ["10.0.0.9"],
    )
    ssrf_res = await ssrf_provider.send(_make_request("https://rebind.example/hook"))
    assert ssrf_res.ok is False
    assert ssrf_res.retryable is False
    assert ssrf_res.error_code == "SSRF_BLOCKED"
    assert called == 0

    # 2. 302 redirect is NOT followed and classified permanent
    redir_provider = HttpWebhookProvider(
        app_env="production",
        allowed_private_hosts=frozenset(),
        transport=httpx2.MockTransport(_redirect_handler),
        dns_resolver=lambda _host: ["93.184.216.34"],
    )
    redir_res = await redir_provider.send(_make_request())
    assert redir_res.ok is False
    assert redir_res.response_code == 302
    assert redir_res.retryable is False
    assert called == 1

    # 3. 429 + Retry-After is retryable and parsed
    def _429_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, headers={"Retry-After": "42"})

    rl_provider = HttpWebhookProvider(
        app_env="production",
        allowed_private_hosts=frozenset(),
        transport=httpx2.MockTransport(_429_handler),
        dns_resolver=lambda _host: ["93.184.216.34"],
    )
    rl_res = await rl_provider.send(_make_request())
    assert rl_res.ok is False
    assert rl_res.response_code == 429
    assert rl_res.retryable is True
    assert rl_res.retry_after_seconds == 42.0

    # 4. 503 retryable, 400 permanent, timeout retryable
    for status, retryable in ((503, True), (400, False)):
        p = HttpWebhookProvider(
            app_env="production",
            allowed_private_hosts=frozenset(),
            transport=httpx2.MockTransport(lambda _r, s=status: httpx2.Response(s)),
            dns_resolver=lambda _host: ["93.184.216.34"],
        )
        res = await p.send(_make_request())
        assert res.ok is False
        assert res.response_code == status
        assert res.retryable is retryable

    def _timeout_handler(_request: httpx2.Request) -> httpx2.Response:
        raise httpx2.TimeoutException("timed out")

    to_provider = HttpWebhookProvider(
        app_env="production",
        allowed_private_hosts=frozenset(),
        transport=httpx2.MockTransport(_timeout_handler),
        dns_resolver=lambda _host: ["93.184.216.34"],
    )
    to_res = await to_provider.send(_make_request())
    assert to_res.ok is False
    assert to_res.retryable is True
    assert to_res.error_code == "TIMEOUT"


@pytest.mark.integration
async def test_event_processor_fans_out_to_scoped_and_global_active_webhooks() -> None:
    evt_id = generate_id("evt")
    user_id = f"usr_{generate_id('evt')}"
    whk_user = generate_id("whk")
    whk_global = generate_id("whk")
    whk_inactive = generate_id("whk")
    whk_other = generate_id("whk")
    now = utc_now()
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            session.add(
                Event(
                    id=evt_id,
                    event_type="payment.completed",
                    source="billing",
                    subject_id=user_id,
                    payload={
                        "order_id": "ord_whk",
                        "amount": 50,
                        "currency": "NGN",
                        "recipient": {"email": "u@example.com", "phone": "+2348000000000"},
                    },
                    payload_hash="a" * 64,
                    occurred_at=now,
                    scheduled_for=None,
                    status="RECEIVED",
                    created_at=now,
                    processed_at=None,
                )
            )
            for wid, uid, active in (
                (whk_user, user_id, True),
                (whk_global, None, True),
                (whk_inactive, user_id, False),
                (whk_other, "usr_someone_else", True),
            ):
                session.add(
                    WebhookEndpoint(
                        id=wid,
                        user_id=uid,
                        url=f"https://example.com/{wid}",
                        secret_ciphertext="cipher",
                        event_types=["payment.completed"],
                        rate_limit_per_min=60,
                        active=active,
                        created_at=now,
                    )
                )

        await process_event(
            factory,
            evt_id,
            rule_engine=rule_engine,
            preference_policy="allow_transactional",
        )

        async with factory() as session:
            whk_ntfs = list(
                (
                    await session.execute(
                        select(Notification).where(
                            Notification.event_id == evt_id,
                            Notification.channel == "webhook",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert {n.webhook_endpoint_id for n in whk_ntfs} == {whk_user, whk_global}
            assert all(n.template_id is None and n.status == "QUEUED" for n in whk_ntfs)

            ntf_ids = [n.id for n in whk_ntfs]
            outbox_streams = set(
                (
                    await session.execute(
                        select(OutboxEvent.stream_name).where(OutboxEvent.entity_id.in_(ntf_ids))
                    )
                )
                .scalars()
                .all()
            )
            assert outbox_streams == {"notifications:webhook"}
    finally:
        async with factory() as session, session.begin():
            ntf_ids = list(
                (
                    await session.execute(
                        select(Notification.id).where(Notification.event_id == evt_id)
                    )
                )
                .scalars()
                .all()
            )
            if ntf_ids:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids)))
            await session.execute(delete(Notification).where(Notification.event_id == evt_id))
            await session.execute(delete(Event).where(Event.id == evt_id))
            await session.execute(
                delete(WebhookEndpoint).where(
                    WebhookEndpoint.id.in_([whk_user, whk_global, whk_inactive, whk_other])
                )
            )
        await engine.dispose()
