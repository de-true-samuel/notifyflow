"""HTTP routes for webhook endpoint management (layer-pure: no SQLAlchemy/Redis imports)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.security import AuthenticatedKey
from notifyflow.notifications.webhooks import create_webhook, deactivate_webhook, list_webhooks
from notifyflow.schemas.webhooks import (
    WebhookCreatedResponse,
    WebhookCreateRequest,
    WebhookListResponse,
)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.get("", response_model=WebhookListResponse)
async def get_webhooks(
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("preferences"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> WebhookListResponse:
    """List webhook endpoints (never exposes signing secrets or ciphertext)."""
    return await list_webhooks(session)


@router.post("", response_model=WebhookCreatedResponse, status_code=201)
async def register_webhook(
    payload: WebhookCreateRequest,
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("preferences"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> WebhookCreatedResponse:
    """Register a webhook endpoint and return its plaintext signing secret ONCE."""
    settings = request.app.state.settings
    return await create_webhook(
        session,
        payload,
        app_env=settings.app_env,
        allowed_private_hosts=settings.allowed_private_hosts_set,
        encryption_key=settings.webhook_secret_encryption_key,
    )


@router.delete("/{webhook_id}", status_code=204)
async def delete_webhook(
    webhook_id: str,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("preferences"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> Response:
    """Soft-deactivate a webhook endpoint."""
    await deactivate_webhook(session, webhook_id)
    return Response(status_code=204)
