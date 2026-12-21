"""Unit tests for retry classification, backoff/jitter, and Retry-After parsing (T-19, FR-14)."""

from __future__ import annotations

import random
from datetime import UTC, datetime

import pytest

from notifyflow.reliability.retry import (
    classify_delivery_outcome,
    compute_retry_delay,
    parse_retry_after,
)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("code", "error_code", "expected_kind", "expected_trips_health"),
    [
        (200, None, "success", False),
        (204, None, "success", False),
        (408, None, "retryable", True),
        (429, None, "retryable", False),
        (500, None, "retryable", True),
        (502, None, "retryable", True),
        (503, None, "retryable", True),
        (504, None, "retryable", True),
        (520, None, "retryable", True),
        (400, None, "permanent", False),
        (401, None, "permanent", False),
        (403, None, "permanent", False),
        (404, None, "permanent", False),
        (410, None, "permanent", False),
        (422, None, "permanent", False),
        (418, None, "permanent", False),
        (301, None, "permanent", False),
        (302, None, "permanent", False),
        (None, "TIMEOUT", "retryable", True),
        (None, "CONNECTION_ERROR", "retryable", True),
        (None, "SMTP_CONNECTION_ERROR", "retryable", True),
        (None, "TEMPLATE_RENDER_ERROR", "permanent", False),
        (None, "SSRF_BLOCKED", "permanent", False),
        (None, "RATE_LIMITED_INTERNAL", "deferred", False),
    ],
)
def test_classification_matrix(
    code: int | None,
    error_code: str | None,
    expected_kind: str,
    expected_trips_health: bool,
) -> None:
    res = classify_delivery_outcome(response_code=code, error_code=error_code)
    assert res.kind == expected_kind
    assert res.trips_health is expected_trips_health


@pytest.mark.unit
def test_exponential_backoff_without_jitter_and_cap() -> None:
    delays = [
        compute_retry_delay(attempt, base_delay=2.0, max_delay=10.0, jitter_enabled=False)
        for attempt in (1, 2, 3, 4, 5)
    ]
    assert delays == [2.0, 4.0, 8.0, 10.0, 10.0]


@pytest.mark.unit
def test_full_jitter_stays_within_zero_and_capped_delay() -> None:
    rng = random.Random(42)
    for attempt in (1, 2, 3, 4):
        cap = min(300.0, 2.0 * (2 ** (attempt - 1)))
        samples = [
            compute_retry_delay(
                attempt,
                base_delay=2.0,
                max_delay=300.0,
                jitter_enabled=True,
                rng=rng,
            )
            for _ in range(50)
        ]
        assert all(0.0 <= s <= cap for s in samples)
        assert len(set(samples)) > 1


@pytest.mark.unit
def test_retry_after_overrides_when_larger_and_is_capped() -> None:
    assert (
        compute_retry_delay(
            1, base_delay=2.0, max_delay=300.0, jitter_enabled=False, retry_after_seconds=45.0
        )
        == 45.0
    )
    assert (
        compute_retry_delay(
            1, base_delay=2.0, max_delay=300.0, jitter_enabled=False, retry_after_seconds=86400.0
        )
        == 300.0
    )
    assert (
        compute_retry_delay(
            4, base_delay=2.0, max_delay=300.0, jitter_enabled=False, retry_after_seconds=3.0
        )
        == 16.0
    )


@pytest.mark.unit
def test_parse_retry_after_integer_http_date_and_edge_cases() -> None:
    now = datetime(2026, 10, 21, 7, 27, 0, tzinfo=UTC)

    assert parse_retry_after("45", now=now, max_delay_seconds=300.0) == 45.0
    assert parse_retry_after("86400", now=now, max_delay_seconds=300.0) == 300.0
    assert parse_retry_after("-5", now=now, max_delay_seconds=300.0) == 0.0
    assert (
        parse_retry_after("Wed, 21 Oct 2026 07:28:00 GMT", now=now, max_delay_seconds=300.0) == 60.0
    )
    assert (
        parse_retry_after("Wed, 21 Oct 2026 07:20:00 GMT", now=now, max_delay_seconds=300.0) == 0.0
    )
    assert parse_retry_after("not-a-date", now=now, max_delay_seconds=300.0) is None
    assert parse_retry_after("nan", now=now, max_delay_seconds=300.0) is None
    assert parse_retry_after("inf", now=now, max_delay_seconds=300.0) is None
    assert parse_retry_after("-inf", now=now, max_delay_seconds=300.0) is None
    assert parse_retry_after(None, now=now, max_delay_seconds=300.0) is None
