"""Passive health circuit breaker and primary/fallback provider selector.

Traceability: T-27, FR-13, ADR-007.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from enum import StrEnum

from notifyflow.providers.base import ChannelProvider, DeliveryRequest, DeliveryResult

logger = logging.getLogger(__name__)


class ProviderHealthState(StrEnum):
    """Passive health state of a primary delivery provider."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    UNHEALTHY = "UNHEALTHY"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """In-process passive circuit breaker tracking consecutive retryable failures."""

    def __init__(
        self,
        *,
        degraded_threshold: int | None = None,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        effective_degraded = (
            min(2, failure_threshold) if degraded_threshold is None else degraded_threshold
        )
        if effective_degraded < 1 or failure_threshold < effective_degraded:
            raise ValueError("Require 1 <= degraded_threshold <= failure_threshold")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be positive")
        self._degraded_threshold = effective_degraded
        self._failure_threshold = failure_threshold
        self._cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._state: ProviderHealthState = ProviderHealthState.HEALTHY
        self._consecutive_failures: int = 0
        self._opened_at: float | None = None
        self._probe_in_flight: bool = False

    @property
    def state(self) -> ProviderHealthState:
        return self._state

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    def allow_primary(self) -> bool:
        """Return True if a request should attempt the primary provider."""
        if self._state in (ProviderHealthState.HEALTHY, ProviderHealthState.DEGRADED):
            return True
        if self._state is ProviderHealthState.HALF_OPEN:
            return False
        # UNHEALTHY: transition to HALF_OPEN for exactly one probe after cooldown
        if self._opened_at is not None and (self._clock() - self._opened_at) >= (
            self._cooldown_seconds
        ):
            self._state = ProviderHealthState.HALF_OPEN
            self._probe_in_flight = True
            return True
        return False

    def record_success(self) -> None:
        """Reset failure counter and close circuit on primary success."""
        if self._state is not ProviderHealthState.HEALTHY:
            logger.info("Provider circuit closed (%s -> HEALTHY)", self._state.value)
        self._state = ProviderHealthState.HEALTHY
        self._consecutive_failures = 0
        self._opened_at = None
        self._probe_in_flight = False

    def record_failure(self, *, retryable: bool) -> None:
        """Update health state after a primary failure (ignores permanent errors)."""
        if not retryable:
            # Permanent errors (400/404/422) prove the provider responded; do not trip health.
            if self._state is ProviderHealthState.HALF_OPEN:
                self._state = ProviderHealthState.HEALTHY
                self._consecutive_failures = 0
                self._opened_at = None
                self._probe_in_flight = False
            return

        self._consecutive_failures += 1
        if self._state is ProviderHealthState.HALF_OPEN:
            self._open_circuit()
            return
        if self._consecutive_failures >= self._failure_threshold:
            self._open_circuit()
            return
        if self._consecutive_failures >= self._degraded_threshold:
            self._state = ProviderHealthState.DEGRADED

    def _open_circuit(self) -> None:
        self._state = ProviderHealthState.UNHEALTHY
        self._opened_at = self._clock()
        self._probe_in_flight = False
        logger.warning(
            "Provider circuit opened (UNHEALTHY) after %d consecutive retryable failures; "
            "cooldown=%.1fs",
            self._consecutive_failures,
            self._cooldown_seconds,
        )


class FailoverProvider:
    """``ChannelProvider`` wrapping a primary and optional fallback with passive failover."""

    def __init__(
        self,
        *,
        primary: ChannelProvider,
        fallback: ChannelProvider | None = None,
        degraded_threshold: int | None = None,
        failure_threshold: int = 5,
        cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self.name = primary.name
        self.channel = primary.channel
        self.breaker = CircuitBreaker(
            degraded_threshold=degraded_threshold,
            failure_threshold=failure_threshold,
            cooldown_seconds=cooldown_seconds,
            clock=clock,
        )

    @property
    def primary_state(self) -> ProviderHealthState:
        return self.breaker.state

    async def send(self, request: DeliveryRequest) -> DeliveryResult:
        """Send via primary when healthy/probing; fall back on open circuit or retryable error."""
        if self.breaker.allow_primary():
            result = await self._primary.send(request)
            if result.ok:
                self.breaker.record_success()
                return result
            self.breaker.record_failure(retryable=result.retryable)
            if result.retryable and self._fallback is not None:
                logger.warning(
                    "Primary provider %s failed (retryable=%s code=%s); falling back to %s",
                    self._primary.name,
                    result.retryable,
                    result.response_code,
                    self._fallback.name,
                )
                return await self._fallback.send(request)
            return result

        if self._fallback is not None:
            return await self._fallback.send(request)

        return DeliveryResult(
            ok=False,
            provider=self._primary.name,
            response_code=None,
            retryable=True,
            error_code="CIRCUIT_OPEN",
            error_message=f"Primary provider {self._primary.name} circuit is open.",
        )
