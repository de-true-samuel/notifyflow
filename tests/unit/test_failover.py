"""Unit tests for passive health circuit breaker & FailoverProvider (T-27, FR-13, ADR-007)."""

from __future__ import annotations

import asyncio

import pytest

from notifyflow.providers.base import ChannelProvider, DeliveryRequest, DeliveryResult
from notifyflow.providers.base import MockChannelProvider as MockProvider
from notifyflow.providers.failover import CircuitBreaker, FailoverProvider, ProviderHealthState


def _make_request(idx: int = 1) -> DeliveryRequest:
    return DeliveryRequest(
        notification_id=f"ntf_test_{idx}",
        event_id=f"evt_test_{idx}",
        channel="email",
        recipient="user@example.com",
        subject="Hello",
        body="World",
        idempotency_key=f"ntf_test_{idx}",
    )


def _breaker_state(breaker: CircuitBreaker) -> ProviderHealthState:
    return breaker.state


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.mark.unit
def test_circuit_breaker_health_transitions_and_cooldown_probe() -> None:
    clock = _FakeClock()
    breaker = CircuitBreaker(
        degraded_threshold=2,
        failure_threshold=5,
        cooldown_seconds=30.0,
        clock=clock,
    )
    assert _breaker_state(breaker) is ProviderHealthState.HEALTHY
    assert breaker.allow_primary() is True

    # 1st failure stays HEALTHY
    breaker.record_failure(retryable=True)
    assert _breaker_state(breaker) is ProviderHealthState.HEALTHY

    # 2nd-4th failures move to DEGRADED
    for _ in range(3):
        breaker.record_failure(retryable=True)
    assert _breaker_state(breaker) is ProviderHealthState.DEGRADED
    assert breaker.allow_primary() is True

    # 5th consecutive retryable failure opens circuit (UNHEALTHY)
    breaker.record_failure(retryable=True)
    assert _breaker_state(breaker) is ProviderHealthState.UNHEALTHY
    assert breaker.allow_primary() is False

    # Before cooldown expires, still blocked
    clock.advance(29.9)
    assert breaker.allow_primary() is False
    assert _breaker_state(breaker) is ProviderHealthState.UNHEALTHY

    # Once cooldown expires, exactly 1 HALF_OPEN probe is permitted
    clock.advance(0.2)
    assert breaker.allow_primary() is True
    assert _breaker_state(breaker) is ProviderHealthState.HALF_OPEN
    # Concurrent callers while probe is in flight route to fallback
    assert breaker.allow_primary() is False

    # Probe retryable failure re-opens circuit and resets cooldown
    breaker.record_failure(retryable=True)
    assert _breaker_state(breaker) is ProviderHealthState.UNHEALTHY
    assert breaker.allow_primary() is False

    # Next cooldown -> probe succeeds -> HEALTHY
    clock.advance(31.0)
    assert breaker.allow_primary() is True
    assert _breaker_state(breaker) is ProviderHealthState.HALF_OPEN
    breaker.record_success()
    assert _breaker_state(breaker) is ProviderHealthState.HEALTHY
    assert breaker.allow_primary() is True


@pytest.mark.unit
def test_circuit_breaker_ignores_permanent_failures() -> None:
    breaker = CircuitBreaker(degraded_threshold=2, failure_threshold=5, cooldown_seconds=30.0)
    for _ in range(10):
        breaker.record_failure(retryable=False)
    assert breaker.state is ProviderHealthState.HEALTHY
    assert breaker.allow_primary() is True


@pytest.mark.unit
async def test_failover_routes_to_fallback_on_open_and_recovers_after_cooldown() -> None:
    clock = _FakeClock()
    primary = MockProvider(name="primary_email", channel="email", default_mode="500")
    fallback = MockProvider(name="fallback_email", channel="email", default_mode="success")
    failover = FailoverProvider(
        primary=primary,
        fallback=fallback,
        degraded_threshold=2,
        failure_threshold=5,
        cooldown_seconds=30.0,
        clock=clock,
    )
    assert isinstance(failover, ChannelProvider)

    # First 5 calls hit primary (500), immediately fail over to fallback, open circuit on #5
    for idx in range(5):
        res = await failover.send(_make_request(idx))
        assert res.ok is True
        assert res.provider == "fallback_email"
    assert len(primary.calls) == 5
    assert len(fallback.calls) == 5
    assert _breaker_state(failover.breaker) is ProviderHealthState.UNHEALTHY

    # Call #6 skips dead primary completely and goes straight to fallback
    res6 = await failover.send(_make_request(6))
    assert res6.ok is True
    assert res6.provider == "fallback_email"
    assert len(primary.calls) == 5
    assert len(fallback.calls) == 6

    # Recover primary and advance past cooldown -> 1 probe closes circuit
    primary.set_mode("success")
    clock.advance(31.0)
    res7 = await failover.send(_make_request(7))
    assert res7.ok is True
    assert res7.provider == "primary_email"
    assert _breaker_state(failover.breaker) is ProviderHealthState.HEALTHY
    assert len(primary.calls) == 6
    assert len(fallback.calls) == 6


@pytest.mark.unit
async def test_failover_does_not_trip_or_fallback_on_permanent_400() -> None:
    primary = MockProvider(name="primary_email", channel="email", default_mode="400")
    fallback = MockProvider(name="fallback_email", channel="email", default_mode="success")
    failover = FailoverProvider(primary=primary, fallback=fallback)

    for idx in range(6):
        res = await failover.send(_make_request(idx))
        assert res.ok is False
        assert res.provider == "primary_email"
        assert res.response_code == 400
    assert failover.primary_state is ProviderHealthState.HEALTHY
    assert len(fallback.calls) == 0


@pytest.mark.unit
async def test_failover_half_open_allows_only_one_concurrent_probe() -> None:
    clock = _FakeClock()
    gate = asyncio.Event()
    primary_calls = 0

    class _SlowPrimary:
        name = "slow_primary"
        channel = "email"

        async def send(self, request: DeliveryRequest) -> DeliveryResult:
            nonlocal primary_calls
            primary_calls += 1
            await gate.wait()
            return DeliveryResult(
                ok=True,
                provider=self.name,
                response_code=200,
                retryable=False,
            )

    fallback = MockProvider(name="fallback_email", channel="email", default_mode="success")
    failover = FailoverProvider(
        primary=_SlowPrimary(),
        fallback=fallback,
        failure_threshold=1,
        cooldown_seconds=10.0,
        clock=clock,
    )
    # Trip circuit directly
    failover.breaker.record_failure(retryable=True)
    assert _breaker_state(failover.breaker) is ProviderHealthState.UNHEALTHY

    clock.advance(11.0)
    probe_task = asyncio.create_task(failover.send(_make_request(1)))
    await asyncio.sleep(0)

    # Concurrent request while probe is in flight routes directly to fallback
    other_res = await failover.send(_make_request(2))
    assert other_res.ok is True
    assert other_res.provider == "fallback_email"
    assert primary_calls == 1

    gate.set()
    probe_res = await probe_task
    assert probe_res.ok is True
    assert probe_res.provider == "slow_primary"
    assert _breaker_state(failover.breaker) is ProviderHealthState.HEALTHY
