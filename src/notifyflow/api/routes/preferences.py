"""HTTP routes for user notification preferences (layer-pure: no SQLAlchemy/Redis imports)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.security import AuthenticatedKey
from notifyflow.notifications.preferences import get_user_preferences, upsert_user_preferences
from notifyflow.schemas.preferences import PreferencesPutRequest, UserPreferencesResponse

router = APIRouter(prefix="/users", tags=["preferences"])


@router.get("/{user_id}/preferences", response_model=UserPreferencesResponse)
async def read_user_preferences(
    user_id: str,
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("preferences"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> UserPreferencesResponse:
    """Return stored preferences merged with the active default policy."""
    policy = request.app.state.settings.default_preference_missing_policy
    return await get_user_preferences(session, user_id, policy=policy)


@router.put("/{user_id}/preferences", response_model=UserPreferencesResponse)
async def update_user_preferences(
    user_id: str,
    payload: PreferencesPutRequest,
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("preferences"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> UserPreferencesResponse:
    """Idempotently upsert user channel/category notification preferences."""
    policy = request.app.state.settings.default_preference_missing_policy
    return await upsert_user_preferences(session, user_id, payload.preferences, policy=policy)
