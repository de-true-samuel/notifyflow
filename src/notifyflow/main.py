"""FastAPI application factory and entrypoint."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from notifyflow import __version__
from notifyflow.api.routes.health import router as health_router
from notifyflow.core.config import Settings, get_settings
from notifyflow.core.errors import register_exception_handlers
from notifyflow.core.ids import generate_id


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI application instance."""
    resolved_settings = settings if settings is not None else get_settings()

    app = FastAPI(
        title=resolved_settings.app_name,
        version=__version__,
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
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    register_exception_handlers(app)
    app.include_router(health_router)
    return app


app = create_app()
