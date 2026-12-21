"""Centralized notification lifecycle state machine (T-12, FR-9).

Enforces all legal transitions across the 8 lifecycle states defined in
docs/ARCHITECTURE.md §4.3.
"""

from __future__ import annotations

from enum import StrEnum

from notifyflow.core.errors import ConflictError


class NotificationStatus(StrEnum):
    """Lifecycle states for a persisted notification record."""

    PENDING = "PENDING"
    QUEUED = "QUEUED"
    SENDING = "SENDING"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    RETRYING = "RETRYING"
    CANCELLED = "CANCELLED"
    DEAD_LETTER = "DEAD_LETTER"


ALLOWED_TRANSITIONS: dict[NotificationStatus, frozenset[NotificationStatus]] = {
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

TERMINAL_STATES: frozenset[NotificationStatus] = frozenset(
    {NotificationStatus.DELIVERED, NotificationStatus.CANCELLED}
)
CANCELLABLE_STATES: frozenset[NotificationStatus] = frozenset(
    {NotificationStatus.PENDING, NotificationStatus.QUEUED, NotificationStatus.RETRYING}
)


class InvalidStateTransitionError(ConflictError):
    """Raised on any illegal notification lifecycle state transition (HTTP 409)."""

    def __init__(
        self,
        *,
        current: NotificationStatus,
        target: NotificationStatus,
        notification_id: str | None = None,
    ) -> None:
        details: dict[str, str] = {
            "current_status": current.value,
            "target_status": target.value,
        }
        if notification_id is not None:
            details["notification_id"] = notification_id
        super().__init__(
            code="INVALID_STATE_TRANSITION",
            message=f"Cannot transition notification from {current.value} to {target.value}.",
            details=details,
        )


def _coerce_status(value: NotificationStatus | str) -> NotificationStatus:
    return value if isinstance(value, NotificationStatus) else NotificationStatus(value)


def can_transition(
    current: NotificationStatus | str,
    target: NotificationStatus | str,
) -> bool:
    """Return True if transitioning from ``current`` to ``target`` is permitted."""
    src = _coerce_status(current)
    dst = _coerce_status(target)
    return dst in ALLOWED_TRANSITIONS[src]


def transition_status(
    current: NotificationStatus | str,
    target: NotificationStatus | str,
    *,
    notification_id: str | None = None,
) -> NotificationStatus:
    """Validate and return ``target`` status, or raise ``InvalidStateTransitionError``."""
    src = _coerce_status(current)
    dst = _coerce_status(target)
    if dst not in ALLOWED_TRANSITIONS[src]:
        raise InvalidStateTransitionError(
            current=src,
            target=dst,
            notification_id=notification_id,
        )
    return dst
