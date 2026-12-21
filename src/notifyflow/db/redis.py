"""Async Redis client factory and readiness check."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from redis.asyncio import Redis

from notifyflow.core.config import Settings

logger = logging.getLogger(__name__)


def create_redis_client(settings: Settings) -> Redis:
    """Create an async Redis client configured from application settings."""
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=settings.health_check_timeout_seconds,
        socket_timeout=settings.health_check_timeout_seconds,
    )


async def check_redis_health(client: Redis, *, timeout_seconds: float = 2.0) -> bool:
    """Return True if Redis responds to ``PING`` within timeout."""
    try:
        ping_coro: Any = client.ping()
        result = await asyncio.wait_for(ping_coro, timeout=timeout_seconds)
        return bool(result)
    except Exception as exc:
        logger.warning("Redis readiness check failed: %s", exc)
        return False
