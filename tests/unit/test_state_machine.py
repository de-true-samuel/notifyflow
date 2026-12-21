"""Exhaustive unit tests for the notification lifecycle state machine (T-12, FR-9)."""

from __future__ import annotations

import pytest

from notifyflow.core.errors import ConflictError
from notifyflow.notifications.state_machine import (
    ALLOWED_TRANSITIONS,
    CANCELLABLE_STATES,
    TERMINAL_STATES,
    InvalidStateTransitionError,
    NotificationStatus,
    can_transition,
    transition_status,
)

EXPECTED_EDGES: dict[NotificationStatus, frozenset[NotificationStatus]] = {
    NotificationStatus.PENDING: frozenset(
        {NotificationStatus.QUEUED, NotificationStatus.CANCELLED}
    ),
    NotificationStatus.QUEUED: frozenset(
        {NotificationStatus.SENDING, NotificationStatus.CANCELLED}
    ),
    NotificationStatus.SENDING: frozenset(
        {
            NotificationStatus.DELIVERED,
            NotificationStatus.FAILED,
            NotificationStatus.RETRYING,
            NotificationStatus.DEAD_LETTER,
        }
    ),
    NotificationStatus.FAILED: frozenset(
        {NotificationStatus.RETRYING, NotificationStatus.DEAD_LETTER}
    ),
    NotificationStatus.RETRYING: frozenset(
        {NotificationStatus.QUEUED, NotificationStatus.CANCELLED}
    ),
    NotificationStatus.DEAD_LETTER: frozenset({NotificationStatus.QUEUED}),
    NotificationStatus.DELIVERED: frozenset(),
    NotificationStatus.CANCELLED: frozenset(),
}


@pytest.mark.unit
def test_all_eight_states_defined() -> None:
    assert {s.value for s in NotificationStatus} == {
        "PENDING",
        "QUEUED",
        "SENDING",
        "DELIVERED",
        "FAILED",
        "RETRYING",
        "CANCELLED",
        "DEAD_LETTER",
    }
    assert ALLOWED_TRANSITIONS == EXPECTED_EDGES
    expected_terminal = frozenset({NotificationStatus.DELIVERED, NotificationStatus.CANCELLED})
    expected_cancellable = frozenset(
        {NotificationStatus.PENDING, NotificationStatus.QUEUED, NotificationStatus.RETRYING}
    )
    assert expected_terminal == TERMINAL_STATES
    assert expected_cancellable == CANCELLABLE_STATES


@pytest.mark.unit
def test_exhaustive_64_state_pair_matrix() -> None:
    for source in NotificationStatus:
        for target in NotificationStatus:
            allowed = target in EXPECTED_EDGES[source]
            assert can_transition(source, target) is allowed
            assert can_transition(source.value, target.value) is allowed
            if allowed:
                assert transition_status(source, target) is target
            else:
                with pytest.raises(InvalidStateTransitionError) as exc_info:
                    transition_status(source, target, notification_id="ntf_test")
                err = exc_info.value
                assert isinstance(err, ConflictError)
                assert err.status_code == 409
                assert err.code == "INVALID_STATE_TRANSITION"
                assert err.details == {
                    "notification_id": "ntf_test",
                    "current_status": source.value,
                    "target_status": target.value,
                }


@pytest.mark.unit
def test_transition_accepts_string_status_values() -> None:
    assert transition_status("PENDING", "QUEUED") is NotificationStatus.QUEUED
    with pytest.raises(ValueError):
        transition_status("UNKNOWN", "QUEUED")
