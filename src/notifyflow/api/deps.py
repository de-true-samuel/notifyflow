"""Shared FastAPI dependencies for database sessions and API-key RBAC auth."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.errors import AppError
from notifyflow.core.security import (
    AuthenticatedKey,
    authenticate_api_key,
    extract_api_key,
    has_required_scope,
    validate_scopes,
)


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield an async SQLAlchemy session from application state."""
    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_session_factory
    async with session_factory() as session:
        yield session


async def get_authenticated_key(
    request: Request,
    x_api_key: Annotated[str | None, Header(alias="X-API-Key")] = None,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
) -> AuthenticatedKey:
    """Validate API key headers and return the authenticated key metadata."""
    raw_key = extract_api_key(x_api_key, authorization)
    if raw_key is None:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Missing or malformed API key.",
        )

    session_factory: async_sessionmaker[AsyncSession] = request.app.state.db_session_factory
    authenticated = await authenticate_api_key(session_factory, raw_key)
    if authenticated is None:
        raise AppError(
            status_code=401,
            code="UNAUTHORIZED",
            message="Invalid, revoked, or expired API key.",
        )

    return authenticated


def require_scopes(*required: str) -> Callable[[AuthenticatedKey], Awaitable[AuthenticatedKey]]:
    """Build a FastAPI dependency enforcing that the caller holds a required scope."""
    validated_required = tuple(validate_scopes(required))

    async def _dependency(
        key: Annotated[AuthenticatedKey, Depends(get_authenticated_key)],
    ) -> AuthenticatedKey:
        if not has_required_scope(key.scopes, validated_required):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="API key lacks required scope for this endpoint.",
                details={"required_scopes": list(validated_required)},
            )
        return key

    return _dependency
