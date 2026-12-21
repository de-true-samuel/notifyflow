"""Email providers (mock adapter added in T-15; SMTP adapter added in T-16)."""

from __future__ import annotations

from collections.abc import Sequence

from notifyflow.providers.base import MockChannelProvider, MockFaultMode


class MockEmailProvider(MockChannelProvider):
    """Fault-injectable mock email provider for unit, load, and failover tests."""

    def __init__(
        self,
        *,
        name: str = "mock_email",
        default_mode: MockFaultMode = "success",
        scripted_modes: Sequence[MockFaultMode] | None = None,
        retry_after_seconds: float = 30.0,
    ) -> None:
        super().__init__(
            name=name,
            channel="email",
            default_mode=default_mode,
            scripted_modes=scripted_modes,
            retry_after_seconds=retry_after_seconds,
        )
