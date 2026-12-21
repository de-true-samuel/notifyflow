"""Provider protocols, request/result dataclasses, and fault-injectable mock base.

Traceability: T-15, FR-12, ADR-007.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

MockFaultMode = Literal["success", "500", "429", "timeout", "400"]


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    """Uniform outbound delivery request passed to any channel provider."""

    notification_id: str
    event_id: str
    channel: str
    recipient: str
    subject: str | None
    body: str
    idempotency_key: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """Uniform outcome returned by any channel provider adapter."""

    ok: bool
    provider: str
    response_code: int | None
    retryable: bool
    retry_after_seconds: float | None = None
    error_code: str | None = None
    error_message: str | None = None
    external_id: str | None = None


@runtime_checkable
class ChannelProvider(Protocol):
    """Base asynchronous channel provider contract."""

    name: str
    channel: str

    async def send(self, request: DeliveryRequest) -> DeliveryResult: ...


@runtime_checkable
class EmailProvider(ChannelProvider, Protocol):
    """Email channel provider protocol."""


@runtime_checkable
class SmsProvider(ChannelProvider, Protocol):
    """SMS channel provider protocol."""


@runtime_checkable
class PushProvider(ChannelProvider, Protocol):
    """Push channel provider protocol."""


@runtime_checkable
class WebhookDispatcher(ChannelProvider, Protocol):
    """Outbound HTTP webhook dispatcher protocol."""


class MockChannelProvider:
    """Controllable mock provider supporting deterministic fault injection."""

    def __init__(
        self,
        *,
        name: str,
        channel: str,
        default_mode: MockFaultMode = "success",
        scripted_modes: Sequence[MockFaultMode] | None = None,
        retry_after_seconds: float = 30.0,
    ) -> None:
        self.name = name
        self.channel = channel
        self._default_mode: MockFaultMode = default_mode
        self._scripted: deque[MockFaultMode] = deque(scripted_modes or ())
        self._retry_after_seconds = retry_after_seconds
        self.calls: list[DeliveryRequest] = []

    def set_mode(self, mode: MockFaultMode) -> None:
        """Override the default outcome mode for subsequent deliveries."""
        self._default_mode = mode

    async def send(self, request: DeliveryRequest) -> DeliveryResult:
        """Record the delivery request and return the configured outcome."""
        self.calls.append(request)
        mode = self._scripted.popleft() if self._scripted else self._default_mode

        if mode == "success":
            return DeliveryResult(
                ok=True,
                provider=self.name,
                response_code=200,
                retryable=False,
                external_id=f"{self.name}_{request.notification_id}_{len(self.calls)}",
            )
        if mode == "500":
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=500,
                retryable=True,
                error_code="PROVIDER_500",
                error_message="Simulated provider HTTP 500 Internal Server Error",
            )
        if mode == "429":
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=429,
                retryable=True,
                retry_after_seconds=self._retry_after_seconds,
                error_code="RATE_LIMITED",
                error_message="Simulated provider HTTP 429 Too Many Requests",
            )
        if mode == "timeout":
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=None,
                retryable=True,
                error_code="TIMEOUT",
                error_message="Simulated provider request timeout",
            )
        # mode == "400"
        return DeliveryResult(
            ok=False,
            provider=self.name,
            response_code=400,
            retryable=False,
            error_code="BAD_REQUEST",
            error_message="Simulated permanent HTTP 400 Bad Request",
        )
