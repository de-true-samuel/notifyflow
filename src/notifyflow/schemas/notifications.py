"""Pydantic DTOs for notification inspection, retry, and cancel APIs (T-18, FR-10)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class DeliveryAttemptResponse(BaseModel):
    """Single delivery attempt audit entry (docs/ARCHITECTURE.md §5.4)."""

    id: str
    attempt_number: int
    provider: str
    status: str
    response_code: int | None = None
    latency_ms: int | None = None
    error: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class NotificationDetailResponse(BaseModel):
    """Response body for ``GET /notifications/{id}`` and ``POST .../cancel``."""

    id: str
    event_id: str
    user_id: str | None = None
    channel: str
    category: str
    template_id: str | None = None
    webhook_endpoint_id: str | None = None
    recipient: str
    status: str
    status_reason: str | None = None
    attempt_count: int
    max_attempts: int
    scheduled_at: datetime | None = None
    next_retry_at: datetime | None = None
    delivered_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime
    delivery_attempts: list[DeliveryAttemptResponse] = Field(default_factory=list)


class NotificationRetryResponse(BaseModel):
    """Response body for ``POST /notifications/{id}/retry`` (202 Accepted)."""

    id: str
    status: str
    attempt_count: int
    max_attempts: int
    message: str
