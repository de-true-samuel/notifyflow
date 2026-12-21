"""Event processor consumer-group worker (T-14, FR-11, NFR-3).

Consumes ``events:ingest`` under consumer group ``event-processors`` and runs
the idempotent fan-out processor.

Run with:
    python -m notifyflow.workers.event_worker
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.config import get_settings
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.processor import process_event
from notifyflow.events.service import EVENTS_INGEST_STREAM
from notifyflow.notifications.rules import RuleEngine
from notifyflow.observability.logging import configure_logging
from notifyflow.observability.metrics import start_worker_metrics_server
from notifyflow.schemas.preferences import PreferencePolicy
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.base import (
    StreamConsumer,
    StreamMessage,
    install_signal_handlers,
)

logger = logging.getLogger(__name__)

EVENT_PROCESSOR_GROUP = "event-processors"


async def handle_event_message(
    message: StreamMessage,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    rule_engine: RuleEngine,
    preference_policy: PreferencePolicy,
    max_attempts: int = 5,
) -> None:
    """Process a single ``events:ingest`` stream message."""
    event_id = message.fields.get("event_id", "").strip()
    if not event_id:
        raise ValueError(f"Stream message {message.message_id} missing required 'event_id' field.")

    await process_event(
        session_factory,
        event_id,
        rule_engine=rule_engine,
        preference_policy=preference_policy,
        max_attempts=max_attempts,
    )


async def run_event_worker() -> None:
    """Initialize rules, seed default templates, and consume ``events:ingest``."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    rule_engine = RuleEngine.from_yaml(settings.rules_config_path)

    stop_event = asyncio.Event()
    install_signal_handlers(stop_event)

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)

    consumer_name = f"event-{socket.gethostname()}-{os.getpid()}"
    metrics_server = None
    if settings.prometheus_enabled and settings.worker_metrics_port > 0:
        metrics_server, _ = start_worker_metrics_server(settings.worker_metrics_port)
        logger.info("Event worker metrics server listening on :%d", settings.worker_metrics_port)

    logger.info(
        "Event worker started (consumer=%s stream=%s group=%s)",
        consumer_name,
        EVENTS_INGEST_STREAM,
        EVENT_PROCESSOR_GROUP,
    )
    try:
        async with session_factory() as session, session.begin():
            inserted = await seed_default_templates(session)
            if inserted:
                logger.info("Seeded %d default v1 templates", inserted)

        async def _handle(msg: StreamMessage) -> None:
            await handle_event_message(
                msg,
                session_factory=session_factory,
                rule_engine=rule_engine,
                preference_policy=settings.default_preference_missing_policy,
            )

        consumer = StreamConsumer(
            redis_client=redis_client,
            stream=EVENTS_INGEST_STREAM,
            group=EVENT_PROCESSOR_GROUP,
            consumer_name=consumer_name,
            handler=_handle,
            claim_idle_ms=settings.redis_consumer_claim_idle_ms,
            block_ms=settings.redis_block_ms,
            stream_maxlen=settings.redis_stream_maxlen,
        )
        await consumer.run_forever(stop_event)
    finally:
        logger.info("Event worker shutting down cleanly.")
        if metrics_server is not None:
            metrics_server.shutdown()
            metrics_server.server_close()
        await redis_client.aclose()
        await engine.dispose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_event_worker())
