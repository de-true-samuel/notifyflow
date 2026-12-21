"""Unit tests for webhook HMAC-SHA256 signing & replay verification (T-23, FR-16, NFR-6)."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from notifyflow.reliability.webhook_signing import (
    DEFAULT_REPLAY_TOLERANCE_SECONDS,
    sign_webhook_payload,
    verify_webhook_signature,
)


@pytest.mark.unit
def test_sign_webhook_payload_matches_deterministic_vector() -> None:
    secret = "whsec_test_secret"
    raw_body = b'{"event":"payment.completed","data":{"order_id":"ord_123"}}'
    ts = 1756141200

    ts_header, sig_header = sign_webhook_payload(secret, raw_body, timestamp=ts)

    expected_digest = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.".encode() + raw_body,
        hashlib.sha256,
    ).hexdigest()
    assert ts_header == str(ts)
    assert sig_header == f"v1={expected_digest}"
    assert DEFAULT_REPLAY_TOLERANCE_SECONDS == 300


@pytest.mark.unit
def test_verify_accepts_valid_signature_within_window() -> None:
    secret = "whsec_valid"
    raw_body = b'{"ok":true}'
    ts = 1_756_141_200
    ts_header, sig_header = sign_webhook_payload(secret, raw_body, timestamp=ts)

    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts + 299,
        )
        is True
    )
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts - 300,
        )
        is True
    )


@pytest.mark.unit
def test_verify_rejects_tampered_body_timestamp_secret_and_stale_window() -> None:
    secret = "whsec_valid"
    raw_body = b'{"amount":100}'
    ts = 1_756_141_200
    ts_header, sig_header = sign_webhook_payload(secret, raw_body, timestamp=ts)

    # Modified body
    assert (
        verify_webhook_signature(
            secret,
            b'{"amount":999}',
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts,
        )
        is False
    )
    # Modified timestamp
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=str(ts + 1),
            signature_header=sig_header,
            now=ts,
        )
        is False
    )
    # Wrong secret
    assert (
        verify_webhook_signature(
            "whsec_wrong",
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts,
        )
        is False
    )
    # Stale (>300s past) and too far future (>300s ahead)
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts + 301,
        )
        is False
    )
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header,
            now=ts - 301,
        )
        is False
    )
    # Malformed headers
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header="not-an-int",
            signature_header=sig_header,
            now=ts,
        )
        is False
    )
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=ts_header,
            signature_header=sig_header.removeprefix("v1="),
            now=ts,
        )
        is False
    )
    assert (
        verify_webhook_signature(
            secret,
            raw_body,
            timestamp_header=None,
            signature_header=sig_header,
            now=ts,
        )
        is False
    )
