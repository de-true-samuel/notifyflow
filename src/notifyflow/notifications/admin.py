"""Admin inspection service querying Redis Streams and PostgreSQL (T-30a, FR-20)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import utc_now
from notifyflow.core.config import Settings
from notifyflow.db.models import DeliveryAttempt, Notification, OutboxEvent
from notifyflow.events.service import EVENTS_INGEST_STREAM
from notifyflow.reliability.dlq import DLQ_STREAM
from notifyflow.schemas.admin import (
    AdminFailedDeliveriesResponse,
    AdminProvidersResponse,
    AdminQueuesResponse,
    AdminWorkersResponse,
    FailedDeliveryItem,
    ProviderHealthItem,
    QueueStatus,
    WorkerConsumerInfo,
)

MONITORED_STREAMS: tuple[str, ...] = (
    EVENTS_INGEST_STREAM,
    "notifications:email",
    "notifications:webhook",
    "notifications:sms",
    "notifications:push",
)


async def get_admin_queues(
    session: AsyncSession,
    redis_client: Redis,
) -> AdminQueuesResponse:
    """Return stream lengths, consumer-group lag/pending, DLQ depth, and outbox count."""
    streams: list[QueueStatus] = []
    for stream in MONITORED_STREAMS:
        length = int(await redis_client.xlen(stream))
        pending_total = 0
        lag_total: int | None = None
        groups_count = 0
        try:
            raw_groups: Any = await redis_client.xinfo_groups(stream)
        except ResponseError:
            raw_groups = []
        for grp in raw_groups:
            groups_count += 1
            pending_total += int(grp.get("pending", 0) or 0)
            grp_lag = grp.get("lag")
            if grp_lag is not None:
                lag_total = (lag_total or 0) + int(grp_lag)
        streams.append(
            QueueStatus(
                stream=stream,
                length=length,
                pending=pending_total,
                lag=lag_total,
                groups=groups_count,
            )
        )

    dlq_depth = int(await redis_client.xlen(DLQ_STREAM))
    unpublished = int(
        (
            await session.execute(
                select(func.count(OutboxEvent.id)).where(OutboxEvent.published_at.is_(None))
            )
        ).scalar_one()
    )
    return AdminQueuesResponse(
        streams=streams,
        dlq_depth=dlq_depth,
        outbox_unpublished_count=unpublished,
    )


async def get_admin_workers(redis_client: Redis) -> AdminWorkersResponse:
    """Return active consumer metadata across all monitored Redis Streams."""
    workers: list[WorkerConsumerInfo] = []
    for stream in MONITORED_STREAMS:
        channel = stream.split(":", 1)[1] if stream.startswith("notifications:") else None
        try:
            raw_groups: Any = await redis_client.xinfo_groups(stream)
        except ResponseError:
            continue
        for grp in raw_groups:
            group_name = str(grp.get("name", ""))
            if not group_name:
                continue
            try:
                raw_consumers: Any = await redis_client.xinfo_consumers(stream, group_name)
            except ResponseError:
                continue
            for consumer in raw_consumers:
                workers.append(
                    WorkerConsumerInfo(
                        stream=stream,
                        channel=channel,
                        group=group_name,
                        name=str(consumer.get("name", "")),
                        pending=int(consumer.get("pending", 0) or 0),
                        idle_ms=int(consumer.get("idle", 0) or 0),
                    )
                )
    return AdminWorkersResponse(workers=workers)


async def get_admin_failed_deliveries(
    session: AsyncSession,
    *,
    channel: str | None = None,
    event_id: str | None = None,
    since: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AdminFailedDeliveriesResponse:
    """Return paginated ``DEAD_LETTER`` notifications with optional filters."""
    filters = [Notification.status == "DEAD_LETTER"]
    if channel is not None:
        filters.append(Notification.channel == channel)
    if event_id is not None:
        filters.append(Notification.event_id == event_id)
    if since is not None:
        filters.append(Notification.updated_at >= since)

    total = int(
        (await session.execute(select(func.count(Notification.id)).where(*filters))).scalar_one()
    )
    rows = (
        (
            await session.execute(
                select(Notification)
                .where(*filters)
                .order_by(Notification.updated_at.desc(), Notification.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    items = [
        FailedDeliveryItem(
            id=row.id,
            event_id=row.event_id,
            channel=row.channel,
            recipient=row.recipient,
            status_reason=row.status_reason,
            attempt_count=row.attempt_count,
            last_error=row.last_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]
    return AdminFailedDeliveriesResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=items,
    )


async def get_admin_providers(
    session: AsyncSession,
    *,
    settings: Settings,
    window_minutes: int = 15,
) -> AdminProvidersResponse:
    """Return configured providers and rolling failure rates from ``delivery_attempts``."""
    cutoff = utc_now() - timedelta(minutes=window_minutes)
    stats_rows = (
        await session.execute(
            select(
                DeliveryAttempt.provider,
                func.count(DeliveryAttempt.id),
                func.count(DeliveryAttempt.id).filter(DeliveryAttempt.status == "FAILED"),
            )
            .where(DeliveryAttempt.started_at >= cutoff)
            .group_by(DeliveryAttempt.provider)
        )
    ).all()
    stats: dict[str, tuple[int, int]] = {
        str(provider): (int(total), int(failed)) for provider, total, failed in stats_rows
    }

    configured: list[tuple[str, str, str]] = [
        (settings.email_provider_primary, "email", "primary"),
        ("mock_sms", "sms", "primary"),
        ("mock_push", "push", "primary"),
        ("http_webhook", "webhook", "primary"),
    ]
    if settings.email_provider_fallback != "none":
        configured.append((f"{settings.email_provider_fallback}_fallback", "email", "fallback"))

    items: list[ProviderHealthItem] = []
    for name, channel, priority in configured:
        total, failed = stats.get(name, (0, 0))
        rate = (failed / total) if total > 0 else 0.0
        if total == 0 or rate < 0.2:
            health = "HEALTHY"
        elif rate < 0.8:
            health = "DEGRADED"
        else:
            health = "UNHEALTHY"
        items.append(
            ProviderHealthItem(
                name=name,
                channel=channel,
                priority=priority,
                health_state=health,
                recent_attempts=total,
                recent_failures=failed,
                recent_failure_rate=round(rate, 4),
            )
        )

    return AdminProvidersResponse(window_minutes=window_minutes, providers=items)
