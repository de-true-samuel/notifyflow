"""FastAPI application factory, lifespan resource management, and entrypoint."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response

from notifyflow import __version__
from notifyflow.api.routes.admin import router as admin_router
from notifyflow.api.routes.events import router as events_router
from notifyflow.api.routes.health import router as health_router
from notifyflow.api.routes.notifications import router as notifications_router
from notifyflow.api.routes.preferences import router as preferences_router
from notifyflow.api.routes.templates import router as templates_router
from notifyflow.api.routes.webhooks import router as webhooks_router
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.errors import register_exception_handlers
from notifyflow.core.ids import generate_id
from notifyflow.db.redis import check_redis_health, create_redis_client
from notifyflow.db.session import check_db_health, create_engine, create_session_factory
from notifyflow.observability.logging import configure_logging, log_context
from notifyflow.observability.metrics import render_metrics
from notifyflow.observability.tracing import child_traceparent, trace_context

http_logger = logging.getLogger("notifyflow.http")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_settings = settings if settings is not None else get_settings()
    configure_logging(resolved_settings.log_level, resolved_settings.log_format)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(resolved_settings)
        session_factory = create_session_factory(engine)
        redis_client = create_redis_client(resolved_settings)

        timeout = resolved_settings.health_check_timeout_seconds

        async def _db_check() -> bool:
            return await check_db_health(engine, timeout_seconds=timeout)

        async def _redis_check() -> bool:
            return await check_redis_health(redis_client, timeout_seconds=timeout)

        app.state.db_engine = engine
        app.state.db_session_factory = session_factory
        app.state.redis_client = redis_client
        app.state.db_health_check = _db_check
        app.state.redis_health_check = _redis_check

        try:
            yield
        finally:
            await redis_client.aclose()
            await engine.dispose()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings

    @app.middleware("http")
    async def attach_request_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming = request.headers.get("x-request-id", "").strip()
        request_id = incoming if incoming else generate_id("req")
        request.state.request_id = request_id
        t0 = time.monotonic()
        active_tp = (
            child_traceparent(request.headers.get("traceparent"))
            if resolved_settings.otel_enabled
            else None
        )
        with log_context(request_id=request_id), trace_context(active_tp):
            response = await call_next(request)
            latency_ms = int((time.monotonic() - t0) * 1000)
            http_logger.info(
                "%s %s -> %d",
                request.method,
                request.url.path,
                response.status_code,
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "latency_ms": latency_ms,
                },
            )
        if active_tp is not None:
            response.headers["traceparent"] = active_tp
        response.headers["X-Request-ID"] = request_id
        return response

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(events_router)
    app.include_router(notifications_router)
    app.include_router(preferences_router)
    app.include_router(templates_router)
    app.include_router(webhooks_router)
    app.include_router(admin_router)

    if resolved_settings.prometheus_enabled:

        @app.get(resolved_settings.prometheus_metrics_path, include_in_schema=False)
        async def prometheus_metrics() -> Response:
            payload, content_type = render_metrics()
            return Response(content=payload, media_type=content_type)

    return app


app = create_app()
