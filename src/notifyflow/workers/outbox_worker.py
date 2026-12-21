"""Standalone transactional outbox relay worker process (T-8, FR-4).

Run with:
    python -m notifyflow.workers.outbox_worker
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

from notifyflow.core.config import get_settings
from notifyflow.db.redis import create_redis_client
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.outbox import relay_outbox_batch

logger = logging.getLogger(__name__)


def _install_signal_handlers(stop_event: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)


async def run_outbox_worker() -> None:
    """Continuously relay unpublished outbox rows to Redis Streams until stopped."""
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    stop_event = asyncio.Event()
    _install_signal_handlers(stop_event)

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)
    redis_client = create_redis_client(settings)

    logger.info(
        "Outbox worker started (batch_size=%d poll_interval=%.2fs)",
        settings.outbox_batch_size,
        settings.outbox_poll_interval_seconds,
    )
    try:
        while not stop_event.is_set():
            try:
                result = await relay_outbox_batch(
                    session_factory,
                    redis_client,
                    batch_size=settings.outbox_batch_size,
                    stream_maxlen=settings.redis_stream_maxlen,
                )
            except Exception as exc:
                logger.exception("Outbox relay loop error: %s", exc)
                should_sleep = True
            else:
                should_sleep = result.claimed == 0 or result.failed > 0

            if should_sleep:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=settings.outbox_poll_interval_seconds,
                    )
    finally:
        logger.info("Outbox worker shutting down cleanly.")
        await redis_client.aclose()
        await engine.dispose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_outbox_worker())
