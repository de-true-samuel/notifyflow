"""Mock push notification provider adapter (T-15, FR-12)."""

from __future__ import annotations

from collections.abc import Sequence

from notifyflow.providers.base import MockChannelProvider, MockFaultMode


class MockPushProvider(MockChannelProvider):
    """Fault-injectable mock push provider conforming to ``PushProvider``."""

    def __init__(
        self,
        *,
        name: str = "mock_push",
        default_mode: MockFaultMode = "success",
        scripted_modes: Sequence[MockFaultMode] | None = None,
        retry_after_seconds: float = 30.0,
    ) -> None:
        super().__init__(
            name=name,
            channel="push",
            default_mode=default_mode,
            scripted_modes=scripted_modes,
            retry_after_seconds=retry_after_seconds,
        )
