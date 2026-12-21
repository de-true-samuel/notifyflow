"""Dead-letter queue (DLQ) publisher for Redis Streams (T-20, FR-15, ADR-006)."""

from __future__ import annotations

import logging
from typing import Any

from redis.asyncio import Redis

from notifyflow.core.clock import format_utc_iso, utc_now

logger = logging.getLogger(__name__)

DLQ_STREAM = "notifications:dlq"


async def push_to_dlq(
    redis_client: Redis,
    *,
    notification_id: str,
    event_id: str,
    channel: str,
    recipient: str,
    provider: str,
    reason: str,
    last_error: str | None,
    response_code: int | None,
    attempt_count: int,
    stream_name: str = DLQ_STREAM,
    maxlen: int = 100_000,
) -> None:
    """Publish a DLQ reference entry safely without rolling back PostgreSQL truth."""
    fields: dict[Any, Any] = {
        "notification_id": notification_id,
        "event_id": event_id,
        "channel": channel,
        "recipient": recipient,
        "provider": provider,
        "reason": reason,
        "attempt_count": str(attempt_count),
        "failed_at": format_utc_iso(utc_now()),
    }
    if last_error is not None:
        fields["last_error"] = last_error[:1000]
    if response_code is not None:
        fields["response_code"] = str(response_code)

    try:
        await redis_client.xadd(stream_name, fields, maxlen=maxlen, approximate=True)
    except Exception as exc:
        logger.error(
            "Failed to publish notification %s to DLQ stream %s (DB DEAD_LETTER preserved): %s",
            notification_id,
            stream_name,
            exc,
        )
