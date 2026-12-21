"""Shared Redis Streams consumer base with XREADGROUP, XAUTOCLAIM, and poison-pill DLQ.

Traceability: T-14, FR-11, NFR-3, ADR-002.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import ResponseError

from notifyflow.core.clock import format_utc_iso, utc_now
from notifyflow.observability.logging import log_context
from notifyflow.observability.metrics import NOTIFICATIONS_DLQ_TOTAL
from notifyflow.observability.tracing import (
    child_traceparent,
    parse_traceparent,
    trace_context,
)

logger = logging.getLogger(__name__)

DEFAULT_DLQ_STREAM = "notifications:dlq"
_MAX_ERROR_LENGTH = 1000


@dataclass(frozen=True, slots=True)
class StreamMessage:
    """Parsed Redis Stream message delivered to a worker handler."""

    message_id: str
    fields: dict[str, str]


MessageHandler = Callable[[StreamMessage], Awaitable[None]]


def install_signal_handlers(stop_event: asyncio.Event) -> None:
    """Install SIGINT/SIGTERM handlers where supported (graceful no-op fallback on Windows)."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)


async def ensure_consumer_group(
    redis_client: Redis,
    stream: str,
    group: str,
    *,
    start_id: str = "0",
) -> None:
    """Create a Redis Stream consumer group idempotently (ignores ``BUSYGROUP``)."""
    try:
        await redis_client.xgroup_create(stream, group, id=start_id, mkstream=True)
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def _normalize_fields(raw_fields: Any) -> dict[str, str]:
    if not raw_fields:
        return {}
    return {str(k): str(v) for k, v in raw_fields.items()}


async def _get_delivery_count(
    redis_client: Redis,
    stream: str,
    group: str,
    message_id: str,
) -> int:
    try:
        entries: Any = await redis_client.xpending_range(
            stream,
            group,
            min=message_id,
            max=message_id,
            count=1,
        )
        if entries:
            return int(entries[0]["times_delivered"])
    except Exception as exc:
        logger.warning("Failed to inspect XPENDING for %s on %s: %s", message_id, stream, exc)
    return 1


class StreamConsumer:
    """Consumer-group loop ensuring XACK only after handler commit + XAUTOCLAIM recovery."""

    def __init__(
        self,
        *,
        redis_client: Redis,
        stream: str,
        group: str,
        consumer_name: str,
        handler: MessageHandler,
        dlq_stream: str = DEFAULT_DLQ_STREAM,
        claim_idle_ms: int = 30_000,
        block_ms: int = 2_000,
        batch_size: int = 10,
        max_deliveries: int = 5,
        stream_maxlen: int = 100_000,
    ) -> None:
        self._redis = redis_client
        self._stream = stream
        self._group = group
        self._consumer_name = consumer_name
        self._handler = handler
        self._dlq_stream = dlq_stream
        self._claim_idle_ms = claim_idle_ms
        self._block_ms = block_ms
        self._batch_size = batch_size
        self._max_deliveries = max_deliveries
        self._stream_maxlen = stream_maxlen

    async def _claim_idle_messages(self) -> list[StreamMessage]:
        raw: Any = await self._redis.xautoclaim(
            self._stream,
            self._group,
            self._consumer_name,
            min_idle_time=self._claim_idle_ms,
            start_id="0-0",
            count=self._batch_size,
        )
        if not raw or len(raw) < 2:
            return []
        claimed_entries = raw[1]
        messages: list[StreamMessage] = []
        for msg_id, fields in claimed_entries:
            if fields is not None:
                messages.append(
                    StreamMessage(message_id=str(msg_id), fields=_normalize_fields(fields))
                )
        return messages

    async def _read_new_messages(self) -> list[StreamMessage]:
        raw: Any = await self._redis.xreadgroup(
            groupname=self._group,
            consumername=self._consumer_name,
            streams={self._stream: ">"},
            count=self._batch_size,
            block=self._block_ms,
        )
        if not raw:
            return []
        messages: list[StreamMessage] = []
        for _stream_name, entries in raw:
            for msg_id, fields in entries:
                if fields is not None:
                    messages.append(
                        StreamMessage(message_id=str(msg_id), fields=_normalize_fields(fields))
                    )
        return messages

    async def _process_message(self, message: StreamMessage) -> None:
        raw_tp = message.fields.get("traceparent")
        child_tp = child_traceparent(raw_tp) if parse_traceparent(raw_tp) is not None else None
        with (
            log_context(
                event_id=message.fields.get("event_id"),
                notification_id=message.fields.get("notification_id"),
            ),
            trace_context(child_tp),
        ):
            try:
                await self._handler(message)
            except Exception as exc:
                deliveries = await _get_delivery_count(
                    self._redis,
                    self._stream,
                    self._group,
                    message.message_id,
                )
                error_text = str(exc)[:_MAX_ERROR_LENGTH]
                if deliveries >= self._max_deliveries:
                    dlq_fields: dict[Any, Any] = {
                        "stream": self._stream,
                        "group": self._group,
                        "message_id": message.message_id,
                        "reason": "poison_pill",
                        "deliveries": str(deliveries),
                        "error": error_text,
                        "failed_at": format_utc_iso(utc_now()),
                    }
                    for key in ("event_id", "notification_id"):
                        if key in message.fields:
                            dlq_fields[key] = message.fields[key]
                    await self._redis.xadd(
                        self._dlq_stream,
                        dlq_fields,
                        maxlen=self._stream_maxlen,
                        approximate=True,
                    )
                    channel = (
                        self._stream.split(":", 1)[1]
                        if self._stream.startswith("notifications:")
                        else "events"
                    )
                    NOTIFICATIONS_DLQ_TOTAL.labels(channel=channel, reason="poison_pill").inc()
                    await self._redis.xack(self._stream, self._group, message.message_id)
                    logger.error(
                        "Poison-pill message moved to DLQ stream=%s msg=%s deliveries=%d: %s",
                        self._stream,
                        message.message_id,
                        deliveries,
                        error_text,
                    )
                else:
                    logger.warning(
                        "Handler failed for stream=%s msg=%s deliveries=%d (left in PEL): %s",
                        self._stream,
                        message.message_id,
                        deliveries,
                        error_text,
                    )
            else:
                await self._redis.xack(self._stream, self._group, message.message_id)

    async def run_once(self) -> int:
        """Reclaim idle PEL entries (if any) or read new messages, processing each."""
        messages = await self._claim_idle_messages()
        if not messages:
            messages = await self._read_new_messages()

        for msg in messages:
            await self._process_message(msg)
        return len(messages)

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Ensure consumer group exists and consume until ``stop_event`` is set."""
        await ensure_consumer_group(self._redis, self._stream, self._group)
        while not stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception(
                    "StreamConsumer loop error stream=%s group=%s: %s",
                    self._stream,
                    self._group,
                    exc,
                )
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=1.0)
