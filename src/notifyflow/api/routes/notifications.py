"""HTTP routes for notification inspection, retry, and cancel (layer-pure)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.security import AuthenticatedKey
from notifyflow.notifications.service import (
    cancel_notification,
    get_notification,
    retry_notification,
)
from notifyflow.schemas.notifications import (
    NotificationDetailResponse,
    NotificationRetryResponse,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/{notification_id}", response_model=NotificationDetailResponse)
async def inspect_notification(
    notification_id: str,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("producer"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> NotificationDetailResponse:
    """Return full notification details and ordered delivery attempts."""
    return await get_notification(session, notification_id)


@router.post(
    "/{notification_id}/retry",
    response_model=NotificationRetryResponse,
    status_code=202,
)
async def retry_dead_letter_notification(
    notification_id: str,
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> NotificationRetryResponse:
    """Admin-only replay of a DEAD_LETTER notification with a fresh retry budget."""
    budget = request.app.state.settings.retry_max_attempts
    return await retry_notification(session, notification_id, retry_budget=budget)


@router.post("/{notification_id}/cancel", response_model=NotificationDetailResponse)
async def cancel_pending_notification(
    notification_id: str,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("producer"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> NotificationDetailResponse:
    """Cancel a PENDING, QUEUED, or RETRYING notification."""
    return await cancel_notification(session, notification_id)
