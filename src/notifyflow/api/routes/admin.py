"""Layer-pure admin inspection endpoints (T-30a, FR-20).

Contains zero direct SQLAlchemy, asyncpg, or Redis imports.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.config import Settings
from notifyflow.core.security import AuthenticatedKey
from notifyflow.notifications.admin import (
    get_admin_failed_deliveries,
    get_admin_providers,
    get_admin_queues,
    get_admin_workers,
)
from notifyflow.schemas.admin import (
    AdminFailedDeliveriesResponse,
    AdminProvidersResponse,
    AdminQueuesResponse,
    AdminWorkersResponse,
)

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/queues", response_model=AdminQueuesResponse)
async def admin_queues(
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> AdminQueuesResponse:
    """Return queue depths, pending/lag counts, DLQ depth, and unpublished outbox count."""
    return await get_admin_queues(session, request.app.state.redis_client)


@router.get("/workers", response_model=AdminWorkersResponse)
async def admin_workers(
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
) -> AdminWorkersResponse:
    """Return active Redis Stream consumers across monitored streams."""
    return await get_admin_workers(request.app.state.redis_client)


@router.get("/failed-deliveries", response_model=AdminFailedDeliveriesResponse)
async def admin_failed_deliveries(
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    session: Annotated[Any, Depends(get_db_session)],
    channel: Annotated[str | None, Query()] = None,
    event_id: Annotated[str | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminFailedDeliveriesResponse:
    """Return paginated ``DEAD_LETTER`` notifications with optional filters."""
    return await get_admin_failed_deliveries(
        session,
        channel=channel,
        event_id=event_id,
        since=since,
        limit=limit,
        offset=offset,
    )


@router.get("/providers", response_model=AdminProvidersResponse)
async def admin_providers(
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    session: Annotated[Any, Depends(get_db_session)],
    window_minutes: Annotated[int, Query(ge=1, le=1440)] = 15,
) -> AdminProvidersResponse:
    """Return configured providers and rolling health derived from delivery attempts."""
    settings: Settings = request.app.state.settings
    return await get_admin_providers(
        session,
        settings=settings,
        window_minutes=window_minutes,
    )
