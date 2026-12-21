"""Read-only HTTP route for templates (layer-pure: no SQLAlchemy/Redis imports)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.security import AuthenticatedKey
from notifyflow.schemas.templates import TemplateListResponse
from notifyflow.templates.seed import list_templates

router = APIRouter(prefix="/templates", tags=["templates"])


@router.get("", response_model=TemplateListResponse)
async def get_templates(
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    session: Annotated[Any, Depends(get_db_session)],
    channel: Annotated[str | None, Query()] = None,
    name: Annotated[str | None, Query()] = None,
) -> TemplateListResponse:
    """List versioned notification templates with optional channel/name filters."""
    return await list_templates(session, channel=channel, name=name)
