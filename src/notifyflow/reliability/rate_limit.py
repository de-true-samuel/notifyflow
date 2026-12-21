"""Atomic Redis Lua sliding-window rate limiter (T-21, FR-17, ADR-010).

Uses Redis server TIME inside the Lua script so horizontally scaled worker hosts
share a single authoritative window without clock-skew drift.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis

logger = logging.getLogger(__name__)

# KEYS[1]: rate limit sorted-set key
# ARGV[1]: window size in milliseconds
# ARGV[2]: max allowed requests in window
# ARGV[3]: unique member id for this request
# Returns: {allowed (1|0), retry_after_ms}
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local window_ms = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])
local member = ARGV[3]

local t = redis.call('TIME')
local now_ms = (tonumber(t[1]) * 1000) + math.floor(tonumber(t[2]) / 1000)
local window_start = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', window_start)
local count = redis.call('ZCARD', key)

if count < limit then
    redis.call('ZADD', key, now_ms, member)
    redis.call('PEXPIRE', key, window_ms)
    return {1, 0}
end

local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
local retry_after_ms = window_ms
if #oldest >= 2 then
    local oldest_score = tonumber(oldest[2])
    retry_after_ms = math.max(1, (oldest_score + window_ms) - now_ms)
end
redis.call('PEXPIRE', key, window_ms)
return {0, retry_after_ms}
"""


def provider_rate_limit_key(provider_name: str) -> str:
    """Return Redis key for a provider-level rate limit bucket."""
    return f"rl:provider:{provider_name}"


def webhook_rate_limit_key(endpoint_id: str) -> str:
    """Return Redis key for a destination webhook endpoint rate limit bucket."""
    return f"rl:webhook:{endpoint_id}"


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Outcome of a single atomic rate-limit check."""

    allowed: bool
    retry_after_seconds: float
    key: str
    degraded: bool = False


class RedisRateLimiter:
    """Coordinated sliding-window rate limiter backed by atomic Redis Lua."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        fallback_retry_after_seconds: float = 5.0,
    ) -> None:
        self._redis = redis_client
        self._fallback_retry_after_seconds = fallback_retry_after_seconds

    async def check(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 60.0,
    ) -> RateLimitDecision:
        """Check and consume 1 token atomically; fail-closed on Redis error."""
        if limit <= 0:
            return RateLimitDecision(
                allowed=False,
                retry_after_seconds=self._fallback_retry_after_seconds,
                key=key,
                degraded=False,
            )

        window_ms = max(1, int(window_seconds * 1000))
        member = secrets.token_hex(8)
        try:
            raw: Any = await self._redis.eval(
                _SLIDING_WINDOW_LUA,
                1,
                key,
                str(window_ms),
                str(limit),
                member,
            )
            allowed = int(raw[0]) == 1
            retry_after_ms = int(raw[1])
            return RateLimitDecision(
                allowed=allowed,
                retry_after_seconds=retry_after_ms / 1000.0,
                key=key,
                degraded=False,
            )
        except Exception as exc:
            logger.warning(
                "Redis rate limit check failed for key=%s; deferring safely: %s",
                key,
                exc,
            )
            return RateLimitDecision(
                allowed=False,
                retry_after_seconds=self._fallback_retry_after_seconds,
                key=key,
                degraded=True,
            )
