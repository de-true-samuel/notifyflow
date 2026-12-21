"""Unit tests for provider protocols and fault-injectable mocks (T-15, FR-12)."""

from __future__ import annotations

import pytest

from notifyflow.providers.base import (
    ChannelProvider,
    DeliveryRequest,
    DeliveryResult,
    EmailProvider,
    PushProvider,
    SmsProvider,
)
from notifyflow.providers.email import MockEmailProvider
from notifyflow.providers.push import MockPushProvider
from notifyflow.providers.sms import MockSmsProvider


def _make_request(channel: str) -> DeliveryRequest:
    return DeliveryRequest(
        notification_id="ntf_123",
        event_id="evt_123",
        channel=channel,
        recipient="target",
        subject="Hello",
        body="World",
        idempotency_key="ntf_123",
    )


@pytest.mark.unit
async def test_mock_providers_conform_to_protocols_and_succeed_by_default() -> None:
    email = MockEmailProvider()
    sms = MockSmsProvider()
    push = MockPushProvider()

    assert isinstance(email, ChannelProvider)
    assert isinstance(email, EmailProvider)
    assert isinstance(sms, SmsProvider)
    assert isinstance(push, PushProvider)

    for provider, channel in ((email, "email"), (sms, "sms"), (push, "push")):
        req = _make_request(channel)
        res = await provider.send(req)
        assert isinstance(res, DeliveryResult)
        assert res.ok is True
        assert res.response_code == 200
        assert res.retryable is False
        assert res.external_id is not None
        assert provider.calls == [req]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("mode", "expected_code", "expected_retryable", "expected_retry_after"),
    [
        ("500", 500, True, None),
        ("429", 429, True, 30.0),
        ("timeout", None, True, None),
        ("400", 400, False, None),
    ],
)
async def test_mock_provider_fault_modes(
    mode: str,
    expected_code: int | None,
    expected_retryable: bool,
    expected_retry_after: float | None,
) -> None:
    provider = MockSmsProvider(default_mode=mode, retry_after_seconds=30.0)  # type: ignore[arg-type]
    res = await provider.send(_make_request("sms"))

    assert res.ok is False
    assert res.response_code == expected_code
    assert res.retryable is expected_retryable
    assert res.retry_after_seconds == expected_retry_after
    assert res.error_code is not None
    assert res.error_message is not None


@pytest.mark.unit
async def test_mock_provider_scripted_sequence_reverts_to_default_after_drain() -> None:
    provider = MockEmailProvider(
        scripted_modes=["500", "429", "success"],
        retry_after_seconds=12.0,
    )
    req = _make_request("email")

    r1 = await provider.send(req)
    r2 = await provider.send(req)
    r3 = await provider.send(req)
    r4 = await provider.send(req)

    assert r1.ok is False and r1.response_code == 500 and r1.retryable is True
    assert r2.ok is False and r2.response_code == 429 and r2.retry_after_seconds == 12.0
    assert r3.ok is True and r3.response_code == 200
    assert r4.ok is True and len(provider.calls) == 4
