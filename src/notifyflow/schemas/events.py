"""Pydantic DTOs and payload size guard for event ingestion (FR-1, FR-2, NFR-5)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from notifyflow.core.clock import ensure_utc, utc_now
from notifyflow.core.errors import AppError
from notifyflow.core.ids import generate_id

EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$")


def ensure_payload_size(byte_length: int, max_bytes: int) -> None:
    """Raise 413 PAYLOAD_TOO_LARGE if serialized event body exceeds ``max_bytes``."""
    if byte_length > max_bytes:
        raise AppError(
            status_code=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"Event payload exceeds maximum size of {max_bytes} bytes.",
            details={"size_bytes": byte_length, "max_bytes": max_bytes},
        )


class EventCreate(BaseModel):
    """Inbound domain event payload for ``POST /events``."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=lambda: generate_id("evt"))
    event_type: str
    source: str
    subject_id: str
    occurred_at: datetime = Field(default_factory=utc_now)
    scheduled_for: datetime | None = None
    payload: dict[str, Any]

    @field_validator("event_id", mode="before")
    @classmethod
    def validate_event_id(cls, value: object) -> str:
        if value is None:
            return generate_id("evt")
        if not isinstance(value, str) or not EVENT_ID_RE.match(value):
            raise ValueError(
                "event_id must match ^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$ when provided."
            )
        return value

    @field_validator("event_type")
    @classmethod
    def validate_event_type(cls, value: str) -> str:
        if not EVENT_TYPE_RE.match(value):
            raise ValueError("event_type must match ^[a-z][a-z0-9_]*(\\.[a-z0-9_]+)+$.")
        return value

    @field_validator("source", "subject_id")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped

    @field_validator("occurred_at", mode="before")
    @classmethod
    def validate_occurred_at(cls, value: object) -> datetime:
        if value is None:
            return utc_now()
        if not isinstance(value, (datetime, str)):
            raise ValueError("occurred_at must be a timezone-aware ISO-8601 timestamp.")
        return ensure_utc(value)

    @field_validator("scheduled_for", mode="before")
    @classmethod
    def validate_scheduled_for(cls, value: object) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, (datetime, str)):
            raise ValueError("scheduled_for must be a timezone-aware ISO-8601 timestamp.")
        return ensure_utc(value)


class EventAcceptedResponse(BaseModel):
    """Response body for ``POST /events`` (202 Accepted or 200 duplicate)."""

    event_id: str
    status: Literal["accepted", "duplicate"]
    received_at: datetime

    @field_validator("received_at", mode="before")
    @classmethod
    def normalize_received_at(cls, value: object) -> datetime:
        if not isinstance(value, (datetime, str)):
            raise ValueError("received_at must be a timezone-aware timestamp.")
        return ensure_utc(value)


class EventNotificationSummary(BaseModel):
    """Summary of a notification generated from an event (docs/ARCHITECTURE.md §5.4)."""

    id: str
    channel: str
    category: str
    template_name: str | None = None
    template_version: int | None = None
    status: str
    attempt_count: int
    last_error: str | None = None


class EventDetailResponse(BaseModel):
    """Response body for ``GET /events/{event_id}`` (FR-3)."""

    event_id: str
    event_type: str
    source: str
    subject_id: str
    status: str
    occurred_at: datetime
    scheduled_for: datetime | None = None
    created_at: datetime
    notifications: list[EventNotificationSummary] = Field(default_factory=list)
