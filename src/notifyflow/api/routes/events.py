"""HTTP route handlers for domain events (layer-pure: no SQLAlchemy or Redis imports)."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from notifyflow.api.deps import get_db_session, require_scopes
from notifyflow.core.errors import AppError
from notifyflow.core.security import AuthenticatedKey
from notifyflow.events.service import get_event, ingest_event
from notifyflow.schemas.events import (
    EventAcceptedResponse,
    EventCreate,
    EventDetailResponse,
    ensure_payload_size,
)

router = APIRouter(prefix="/events", tags=["events"])

_TIMESTAMP_FIELDS = frozenset({"occurred_at", "scheduled_for"})


def _error_from_validation(exc: ValidationError) -> AppError:
    errors = exc.errors()
    for err in errors:
        loc = err.get("loc", ())
        msg = str(err.get("msg", "")).lower()
        if any(field in _TIMESTAMP_FIELDS for field in loc) and (
            "timestamp" in msg or "timezone" in msg or "naive" in msg
        ):
            return AppError(
                status_code=422,
                code="INVALID_TIMESTAMP",
                message="Timestamps must be valid timezone-aware ISO-8601 values.",
                details={"errors": jsonable_encoder(errors)},
            )
    return AppError(
        status_code=422,
        code="VALIDATION_ERROR",
        message="Event validation failed.",
        details={"errors": jsonable_encoder(errors)},
    )


@router.post(
    "",
    response_model=EventAcceptedResponse,
    status_code=202,
    responses={200: {"model": EventAcceptedResponse}},
)
async def create_event(
    request: Request,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("producer"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> JSONResponse:
    """Ingest a domain event durably and return immediately without blocking on delivery."""
    raw_body = await request.body()
    ensure_payload_size(len(raw_body), request.app.state.settings.max_event_payload_bytes)

    try:
        parsed_body = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request body must be valid UTF-8 JSON.",
        ) from exc

    if not isinstance(parsed_body, dict):
        raise AppError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request body must be a JSON object.",
        )

    try:
        event_data = EventCreate.model_validate(parsed_body)
    except ValidationError as exc:
        raise _error_from_validation(exc) from exc

    result = await ingest_event(session, event_data)
    response_dto = EventAcceptedResponse(
        event_id=result.event_id,
        status=result.status,
        received_at=result.received_at,
    )
    status_code = 202 if result.status == "accepted" else 200
    return JSONResponse(status_code=status_code, content=response_dto.model_dump(mode="json"))


@router.get("/{event_id}", response_model=EventDetailResponse)
async def inspect_event(
    event_id: str,
    _key: Annotated[AuthenticatedKey, Depends(require_scopes("producer"))],
    session: Annotated[Any, Depends(get_db_session)],
) -> EventDetailResponse:
    """Return persisted event metadata and generated notification summaries."""
    return await get_event(session, event_id)
