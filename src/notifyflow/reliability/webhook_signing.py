"""Webhook HMAC-SHA256 signing & replay verification (T-23, FR-16, NFR-6, ADR-008).

Signature format (docs/RELIABILITY_AND_FAILURE_MODES.md §7.1):
    X-Signature: v1=<hex(HMAC-SHA256(secret, "{X-Timestamp}.{raw_body}"))>
"""

from __future__ import annotations

import hashlib
import hmac
import time

SIGNATURE_VERSION_PREFIX = "v1="
DEFAULT_REPLAY_TOLERANCE_SECONDS = 300


def sign_webhook_payload(
    secret: str,
    raw_body: bytes,
    *,
    timestamp: int | None = None,
) -> tuple[str, str]:
    """Return ``(timestamp_header, signature_header)`` for an outbound webhook body."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    ts_str = str(ts)
    signed_payload = f"{ts_str}.".encode() + raw_body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return ts_str, f"{SIGNATURE_VERSION_PREFIX}{digest}"


def verify_webhook_signature(
    secret: str,
    raw_body: bytes,
    *,
    timestamp_header: str | None,
    signature_header: str | None,
    now: int | None = None,
    tolerance_seconds: int = DEFAULT_REPLAY_TOLERANCE_SECONDS,
) -> bool:
    """Verify a signed webhook request in constant time with replay-window enforcement."""
    if not timestamp_header or not signature_header:
        return False
    if not signature_header.startswith(SIGNATURE_VERSION_PREFIX):
        return False

    try:
        ts = int(timestamp_header.strip())
    except ValueError:
        return False

    current_ts = int(time.time()) if now is None else int(now)
    if abs(current_ts - ts) > tolerance_seconds:
        return False

    _, expected_signature = sign_webhook_payload(secret, raw_body, timestamp=ts)
    return hmac.compare_digest(expected_signature, signature_header.strip())
