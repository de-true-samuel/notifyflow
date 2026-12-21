"""Standalone durable scheduler worker polling PENDING & RETRYING rows (T-28, FR-14, FR-19).

Run with:
    python -m notifyflow.workers.scheduler_worker
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from notifyflow.core.config import get_settings
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.notifications.scheduler import promote_due_notifications
from notifyflow.workers.base import install_signal_handlers

logger = logging.getLogger(__name__)


async def run_scheduler_worker() -> None:
    """Continuously promote due scheduled and retrying notifications until stopped."""
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    stop_event = asyncio.Event()
    install_signal_handlers(stop_event)

    engine = create_engine(settings)
    session_factory = create_session_factory(engine)

    logger.info(
        "Scheduler worker started (batch_size=%d poll_interval=%.2fs)",
        settings.scheduler_batch_size,
        settings.scheduler_poll_interval_seconds,
    )
    try:
        while not stop_event.is_set():
            try:
                result = await promote_due_notifications(
                    session_factory,
                    batch_size=settings.scheduler_batch_size,
                )
            except Exception as exc:
                logger.exception("Scheduler loop error: %s", exc)
                should_sleep = True
            else:
                if result.total > 0:
                    logger.info(
                        "Scheduler promoted %d notifications (pending=%d retrying=%d)",
                        result.total,
                        result.pending_promoted,
                        result.retrying_promoted,
                    )
                should_sleep = (
                    result.pending_promoted < settings.scheduler_batch_size
                    and result.retrying_promoted < settings.scheduler_batch_size
                )

            if should_sleep:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=settings.scheduler_poll_interval_seconds,
                    )
    finally:
        logger.info("Scheduler worker shutting down cleanly.")
        await engine.dispose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run_scheduler_worker())
