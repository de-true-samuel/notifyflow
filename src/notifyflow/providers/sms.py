"""Mock SMS provider adapter (T-15, FR-12)."""

from __future__ import annotations

from collections.abc import Sequence

from notifyflow.providers.base import MockChannelProvider, MockFaultMode


class MockSmsProvider(MockChannelProvider):
    """Fault-injectable mock SMS provider conforming to ``SmsProvider``."""

    def __init__(
        self,
        *,
        name: str = "mock_sms",
        default_mode: MockFaultMode = "success",
        scripted_modes: Sequence[MockFaultMode] | None = None,
        retry_after_seconds: float = 30.0,
    ) -> None:
        super().__init__(
            name=name,
            channel="sms",
            default_mode=default_mode,
            scripted_modes=scripted_modes,
            retry_after_seconds=retry_after_seconds,
        )
