"""Transactional outbox relay polling PostgreSQL and publishing to Redis Streams.

Uses ``SELECT ... FOR UPDATE SKIP LOCKED`` so multiple relay instances never claim
or publish the same row concurrently (ADR-003, FR-4, NFR-2).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import utc_now
from notifyflow.db.models import OutboxEvent

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 1000


@dataclass(frozen=True, slots=True)
class OutboxBatchResult:
    """Counts produced by a single relay batch iteration."""

    claimed: int
    published: int
    failed: int


def _to_stream_fields(row: OutboxEvent) -> dict[Any, Any]:
    fields: dict[Any, Any] = {
        "outbox_id": row.id,
        "message_type": row.message_type,
    }
    for key, value in row.payload.items():
        if value is not None:
            fields[str(key)] = str(value)
    return fields


async def relay_outbox_batch(
    session_factory: async_sessionmaker[AsyncSession],
    redis_client: Redis,
    *,
    batch_size: int = 100,
    stream_maxlen: int = 100_000,
) -> OutboxBatchResult:
    """Claim unpublished outbox rows and publish them to their target Redis Streams."""
    published = 0
    failed = 0

    async with session_factory() as session, session.begin():
        stmt = (
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        rows = list((await session.execute(stmt)).scalars().all())

        for row in rows:
            try:
                await redis_client.xadd(
                    row.stream_name,
                    _to_stream_fields(row),
                    maxlen=stream_maxlen,
                    approximate=True,
                )
            except Exception as exc:
                row.attempts += 1
                row.last_error = str(exc)[:_MAX_ERROR_LENGTH]
                failed += 1
                logger.warning(
                    "Outbox publish failed for outbox_id=%s stream=%s attempt=%d: %s",
                    row.id,
                    row.stream_name,
                    row.attempts,
                    row.last_error,
                )
            else:
                row.published_at = utc_now()
                row.last_error = None
                published += 1

    return OutboxBatchResult(claimed=len(rows), published=published, failed=failed)
