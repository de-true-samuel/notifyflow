"""Pydantic DTOs for read-only template inspection (T-11, FR-7)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class TemplateSummary(BaseModel):
    """Public metadata for a versioned notification template."""

    id: str
    name: str
    version: int
    channel: str
    subject: str | None = None
    body: str
    is_active: bool
    created_at: datetime


class TemplateListResponse(BaseModel):
    """Response body for ``GET /templates``."""

    templates: list[TemplateSummary]
