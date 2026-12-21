"""Unit tests for event schemas, payload size guard, and canonical hashing.

Traceability: T-5, FR-1, FR-2, NFR-5.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from notifyflow.core.errors import AppError
from notifyflow.reliability.idempotency import (
    build_notification_idempotency_key,
    compute_event_payload_hash,
)
from notifyflow.schemas.events import EventAcceptedResponse, EventCreate, ensure_payload_size


@pytest.mark.unit
def test_valid_event_with_client_id_normalizes_timestamps_to_utc() -> None:
    event = EventCreate(
        event_id="order-service:ord-456",
        event_type="order.created",
        source="order-service",
        subject_id="usr_456",
        occurred_at="2026-08-25T18:00:00+01:00",  # type: ignore[arg-type]
        scheduled_for="2026-08-30T11:00:00+01:00",  # type: ignore[arg-type]
        payload={"order_id": "ord_456", "amount": 125.5},
    )

    assert event.event_id == "order-service:ord-456"
    assert event.occurred_at == datetime(2026, 8, 25, 17, 0, 0, tzinfo=UTC)
    assert event.scheduled_for == datetime(2026, 8, 30, 10, 0, 0, tzinfo=UTC)


@pytest.mark.unit
def test_valid_event_with_nested_event_type_and_omitted_id_and_occurred_at() -> None:
    event = EventCreate(
        event_type="payment.refund.completed",
        source="payment-service",
        subject_id="usr_789",
        payload={"refund_id": "ref_1"},
    )

    assert event.event_id.startswith("evt_")
    assert len(event.event_id) == 30  # "evt_" + 26-char ULID
    assert event.occurred_at.tzinfo == UTC
    assert event.scheduled_for is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_event_type",
    ["OrderCreated", "order", "", "123.abc", "order.", ".created", "order.created!"],
)
def test_invalid_event_type_rejected(bad_event_type: str) -> None:
    with pytest.raises(ValidationError):
        EventCreate(
            event_type=bad_event_type,
            source="order-service",
            subject_id="usr_1",
            payload={},
        )


@pytest.mark.unit
@pytest.mark.parametrize("bad_event_id", ["a", "has spaces", "../evil", "x" * 129])
def test_invalid_event_id_rejected(bad_event_id: str) -> None:
    with pytest.raises(ValidationError):
        EventCreate(
            event_id=bad_event_id,
            event_type="order.created",
            source="order-service",
            subject_id="usr_1",
            payload={},
        )


@pytest.mark.unit
@pytest.mark.parametrize("field", ["source", "subject_id"])
def test_blank_source_or_subject_rejected(field: str) -> None:
    kwargs: dict[str, object] = {
        "event_type": "order.created",
        "source": "order-service",
        "subject_id": "usr_1",
        "payload": {},
    }
    kwargs[field] = "   "
    with pytest.raises(ValidationError):
        EventCreate.model_validate(kwargs)


@pytest.mark.unit
@pytest.mark.parametrize("bad_payload", [["list"], "string", 123, None])
def test_non_object_payload_rejected(bad_payload: object) -> None:
    with pytest.raises(ValidationError):
        EventCreate.model_validate(
            {
                "event_type": "order.created",
                "source": "order-service",
                "subject_id": "usr_1",
                "payload": bad_payload,
            }
        )


@pytest.mark.unit
@pytest.mark.parametrize("field", ["occurred_at", "scheduled_for"])
def test_naive_timestamp_rejected(field: str) -> None:
    kwargs: dict[str, object] = {
        "event_type": "order.created",
        "source": "order-service",
        "subject_id": "usr_1",
        "payload": {},
        field: "2026-08-25T17:00:00",
    }
    with pytest.raises(ValidationError):
        EventCreate.model_validate(kwargs)

    kwargs[field] = datetime(2026, 8, 25, 17, 0, 0)
    with pytest.raises(ValidationError):
        EventCreate.model_validate(kwargs)


@pytest.mark.unit
def test_ensure_payload_size_guard_enforces_exact_boundary() -> None:
    ensure_payload_size(65536, 65536)
    with pytest.raises(AppError) as exc_info:
        ensure_payload_size(65537, 65536)
    assert exc_info.value.status_code == 413
    assert exc_info.value.code == "PAYLOAD_TOO_LARGE"


@pytest.mark.unit
def test_canonical_hash_is_invariant_to_key_order_and_sensitive_to_content() -> None:
    h1 = compute_event_payload_hash(
        event_type="order.created",
        source="order-service",
        subject_id="usr_1",
        payload={"b": 2, "a": {"z": True, "y": "₦500"}},
    )
    h2 = compute_event_payload_hash(
        event_type="order.created",
        source="order-service",
        subject_id="usr_1",
        payload={"a": {"y": "₦500", "z": True}, "b": 2},
    )
    assert h1 == h2
    assert len(h1) == 64

    h_diff_payload = compute_event_payload_hash(
        event_type="order.created",
        source="order-service",
        subject_id="usr_1",
        payload={"a": {"y": "₦501", "z": True}, "b": 2},
    )
    h_diff_source = compute_event_payload_hash(
        event_type="order.created",
        source="other-service",
        subject_id="usr_1",
        payload={"b": 2, "a": {"z": True, "y": "₦500"}},
    )
    assert h1 != h_diff_payload
    assert h1 != h_diff_source


@pytest.mark.unit
def test_build_notification_idempotency_key_matches_spec() -> None:
    key = build_notification_idempotency_key(
        "evt_123",
        "r_order_email",
        "email",
        "user@example.com",
    )
    assert key == "evt_123:r_order_email:email:user@example.com"


@pytest.mark.unit
def test_event_accepted_response_serializes_utc() -> None:
    plus_one = timezone(timedelta(hours=1))
    resp = EventAcceptedResponse(
        event_id="evt_123",
        status="accepted",
        received_at=datetime(2026, 8, 25, 18, 0, 0, tzinfo=plus_one),
    )
    dumped = resp.model_dump(mode="json")
    assert dumped["event_id"] == "evt_123"
    assert dumped["status"] == "accepted"
    assert dumped["received_at"].endswith("Z") or "+00:00" in dumped["received_at"]
