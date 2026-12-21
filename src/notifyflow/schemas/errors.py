"""Standard JSON error envelope DTOs (docs/ARCHITECTURE.md §5.1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    """Inner error payload."""

    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    request_id: str


class ErrorEnvelope(BaseModel):
    """Top-level error response wrapper."""

    error: ErrorDetail
