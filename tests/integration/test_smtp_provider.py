"""Integration tests for SmtpEmailProvider against live Mailpit (T-16, FR-12)."""

from __future__ import annotations

import httpx2
import pytest

from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.providers.base import DeliveryRequest, EmailProvider
from notifyflow.providers.email import SmtpEmailProvider

MAILPIT_API = "http://localhost:8025/api/v1"


@pytest.mark.integration
async def test_smtp_provider_delivers_email_visible_in_mailpit() -> None:
    settings = get_settings()
    ntf_id = generate_id("ntf")
    evt_id = generate_id("evt")
    subject = f"NotifyFlow SMTP Test {ntf_id}"
    recipient = f"test-{ntf_id}@example.com"
    html_body = f"<p>Hello from <strong>{ntf_id}</strong></p>"

    provider = SmtpEmailProvider(
        host=settings.smtp_host,
        port=settings.smtp_port,
        from_address=settings.email_from_address,
        username=settings.smtp_username or None,
        password=settings.smtp_password or None,
        use_tls=settings.smtp_use_tls,
        timeout_seconds=5.0,
    )
    assert isinstance(provider, EmailProvider)

    req = DeliveryRequest(
        notification_id=ntf_id,
        event_id=evt_id,
        channel="email",
        recipient=recipient,
        subject=subject,
        body=html_body,
        idempotency_key=ntf_id,
    )
    result = await provider.send(req)
    assert result.ok is True
    assert result.provider == "smtp"
    assert result.response_code == 250
    assert result.retryable is False

    # Verify via Mailpit HTTP API
    async with httpx2.AsyncClient(timeout=5.0) as client:
        list_resp = await client.get(f"{MAILPIT_API}/messages", params={"query": subject})
        assert list_resp.status_code == 200
        messages = list_resp.json()["messages"]
        assert len(messages) >= 1
        matched = next(m for m in messages if m["Subject"] == subject)
        msg_id = matched["ID"]

        detail_resp = await client.get(f"{MAILPIT_API}/message/{msg_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["To"][0]["Address"] == recipient
        assert detail["Subject"] == subject
        assert ntf_id in detail["HTML"]

        # Clean up test message
        await client.request("DELETE", f"{MAILPIT_API}/messages", json={"IDs": [msg_id]})


@pytest.mark.integration
async def test_smtp_provider_connection_refused_returns_retryable_result() -> None:
    provider = SmtpEmailProvider(
        host="127.0.0.1",
        port=59995,
        from_address="noreply@notifyflow.local",
        timeout_seconds=1.0,
    )
    req = DeliveryRequest(
        notification_id="ntf_refused",
        event_id="evt_refused",
        channel="email",
        recipient="fail@example.com",
        subject="Should fail",
        body="<p>Body</p>",
        idempotency_key="ntf_refused",
    )
    result = await provider.send(req)
    assert result.ok is False
    assert result.provider == "smtp"
    assert result.retryable is True
    assert result.error_code is not None
    assert result.error_message is not None
