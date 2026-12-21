"""Health and readiness probe routes (layer-pure: no SQLAlchemy or Redis imports)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from notifyflow import __version__

HealthCheckFn = Callable[[], Awaitable[bool]]

router = APIRouter(tags=["health"])


def get_db_health_check(request: Request) -> HealthCheckFn:
    """Retrieve the configured database readiness check from app state."""
    check: HealthCheckFn = request.app.state.db_health_check
    return check


def get_redis_health_check(request: Request) -> HealthCheckFn:
    """Retrieve the configured Redis readiness check from app state."""
    check: HealthCheckFn = request.app.state.redis_health_check
    return check


@router.get("/health")
async def health() -> dict[str, str]:
    """Public liveness probe."""
    return {"status": "ok", "version": __version__}


@router.get("/ready")
async def ready(
    db_check: Annotated[HealthCheckFn, Depends(get_db_health_check)],
    redis_check: Annotated[HealthCheckFn, Depends(get_redis_health_check)],
) -> JSONResponse:
    """Public readiness probe checking PostgreSQL and Redis reachability."""
    db_ok = await db_check()
    redis_ok = await redis_check()

    all_ok = db_ok and redis_ok
    payload = {
        "status": "ok" if all_ok else "degraded",
        "db": "ok" if db_ok else "error",
        "redis": "ok" if redis_ok else "error",
    }
    return JSONResponse(status_code=200 if all_ok else 503, content=payload)
