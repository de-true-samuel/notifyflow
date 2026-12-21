"""Pydantic DTOs for admin inspection APIs (T-30a, FR-20)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class QueueStatus(BaseModel):
    """Stream depth, consumer-group lag, and pending count for one stream."""

    stream: str
    length: int
    pending: int
    lag: int | None
    groups: int


class AdminQueuesResponse(BaseModel):
    """Response body for ``GET /admin/queues``."""

    streams: list[QueueStatus]
    dlq_depth: int
    outbox_unpublished_count: int


class WorkerConsumerInfo(BaseModel):
    """Active consumer metadata reported by Redis ``XINFO CONSUMERS``."""

    stream: str
    channel: str | None
    group: str
    name: str
    pending: int
    idle_ms: int


class AdminWorkersResponse(BaseModel):
    """Response body for ``GET /admin/workers``."""

    workers: list[WorkerConsumerInfo]


class FailedDeliveryItem(BaseModel):
    """Summary of one ``DEAD_LETTER`` notification."""

    id: str
    event_id: str
    channel: str
    recipient: str
    status_reason: str | None
    attempt_count: int
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class AdminFailedDeliveriesResponse(BaseModel):
    """Paginated response body for ``GET /admin/failed-deliveries``."""

    total: int
    limit: int
    offset: int
    items: list[FailedDeliveryItem]


class ProviderHealthItem(BaseModel):
    """Configured provider status derived from recent delivery attempts."""

    name: str
    channel: str
    priority: str
    health_state: str
    recent_attempts: int
    recent_failures: int
    recent_failure_rate: float


class AdminProvidersResponse(BaseModel):
    """Response body for ``GET /admin/providers``."""

    window_minutes: int
    providers: list[ProviderHealthItem]
