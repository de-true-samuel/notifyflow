"""Retry classification, exponential backoff + full jitter, and Retry-After parsing.

Follows docs/RELIABILITY_AND_FAILURE_MODES.md §4 (T-19, FR-14, ADR-006).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

from notifyflow.core.clock import ensure_utc, utc_now

FailureKind = Literal["success", "retryable", "permanent", "deferred"]

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})
_PERMANENT_ERROR_CODES: frozenset[str] = frozenset(
    {"TEMPLATE_RENDER_ERROR", "SSRF_BLOCKED", "BAD_REQUEST"}
)
_RETRYABLE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "TIMEOUT",
        "CONNECTION_ERROR",
        "SMTP_CONNECTION_ERROR",
        "DNS_ERROR",
        "PROVIDER_500",
        "RATE_LIMITED",
    }
)


@dataclass(frozen=True, slots=True)
class ClassificationResult:
    """Normalized classification for a delivery outcome."""

    kind: FailureKind
    reason: str
    trips_health: bool


def classify_delivery_outcome(
    *,
    response_code: int | None,
    error_code: str | None = None,
) -> ClassificationResult:
    """Classify an HTTP/SMTP response code or domain error per §4.3 matrix."""
    if error_code == "RATE_LIMITED_INTERNAL":
        return ClassificationResult(
            kind="deferred", reason="internal_rate_limit", trips_health=False
        )
    if error_code in _PERMANENT_ERROR_CODES:
        return ClassificationResult(kind="permanent", reason=error_code.lower(), trips_health=False)

    if response_code is not None:
        if 200 <= response_code < 300:
            return ClassificationResult(kind="success", reason="delivered", trips_health=False)
        if response_code == 429:
            return ClassificationResult(kind="retryable", reason="rate_limited", trips_health=False)
        if response_code in _RETRYABLE_STATUS_CODES or 500 <= response_code < 600:
            return ClassificationResult(
                kind="retryable",
                reason=f"http_{response_code}",
                trips_health=True,
            )
        if 300 <= response_code < 400:
            return ClassificationResult(
                kind="permanent",
                reason="redirect_blocked",
                trips_health=False,
            )
        if 400 <= response_code < 500:
            return ClassificationResult(
                kind="permanent",
                reason=f"http_{response_code}",
                trips_health=False,
            )

    if error_code in _RETRYABLE_ERROR_CODES:
        return ClassificationResult(kind="retryable", reason=error_code.lower(), trips_health=True)

    return ClassificationResult(kind="retryable", reason="transient_error", trips_health=True)


def parse_retry_after(
    header_value: str | None,
    *,
    now: datetime | None = None,
    max_delay_seconds: float = 300.0,
) -> float | None:
    """Parse ``Retry-After`` header (integer seconds or RFC 7231 HTTP-date).

    Returns clamped seconds in ``[0.0, max_delay_seconds]``, or ``None`` if absent/invalid.
    """
    if header_value is None:
        return None
    stripped = header_value.strip()
    if not stripped:
        return None

    # Integer / numeric seconds
    try:
        seconds = float(stripped)
    except ValueError:
        seconds_parsed: float | None = None
    else:
        seconds_parsed = seconds

    if seconds_parsed is not None:
        if not math.isfinite(seconds_parsed):
            return None
        return min(max_delay_seconds, max(0.0, seconds_parsed))

    # RFC 7231 HTTP-date
    try:
        parsed_dt = parsedate_to_datetime(stripped)
    except (TypeError, ValueError):
        return None

    if parsed_dt.tzinfo is None:
        parsed_dt = parsed_dt.replace(tzinfo=UTC)
    ref = ensure_utc(now) if now is not None else utc_now()
    delta = (parsed_dt.astimezone(UTC) - ref).total_seconds()
    return min(max_delay_seconds, max(0.0, delta))


def compute_retry_delay(
    attempt: int,
    *,
    base_delay: float = 2.0,
    max_delay: float = 300.0,
    jitter_enabled: bool = True,
    retry_after_seconds: float | None = None,
    rng: random.Random | None = None,
) -> float:
    """Compute non-blocking retry delay using capped exponential backoff + optional full jitter."""
    exponent = max(0, attempt - 1)
    capped = min(max_delay, base_delay * (2**exponent))
    if jitter_enabled:
        rand = rng if rng is not None else random
        delay = rand.uniform(0.0, capped)
    else:
        delay = capped

    if retry_after_seconds is not None:
        clamped_after = max(0.0, retry_after_seconds)
        delay = min(max_delay, max(delay, clamped_after))

    return delay
