"""Pydantic DTOs for webhook endpoint management (T-22, FR-16, NFR-6)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from notifyflow.schemas.events import EVENT_TYPE_RE


class WebhookCreateRequest(BaseModel):
    """Request body for ``POST /webhooks``."""

    model_config = ConfigDict(extra="forbid")

    user_id: str | None = None
    url: str
    event_types: list[str] = Field(min_length=1)
    rate_limit_per_min: int = Field(default=60, ge=1, le=6000)

    @field_validator("event_types")
    @classmethod
    def validate_event_types(cls, values: list[str]) -> list[str]:
        for et in values:
            if not EVENT_TYPE_RE.match(et):
                raise ValueError(f"Invalid event_type {et!r}.")
        return list(dict.fromkeys(values))


class WebhookResponse(BaseModel):
    """Public webhook endpoint representation (NEVER exposes secrets/ciphertext)."""

    id: str
    user_id: str | None = None
    url: str
    event_types: list[str]
    rate_limit_per_min: int
    active: bool
    created_at: datetime


class WebhookCreatedResponse(WebhookResponse):
    """Returned ONCE by ``POST /webhooks`` including plaintext ``signing_secret``."""

    signing_secret: str


class WebhookListResponse(BaseModel):
    """Response body for ``GET /webhooks``."""

    webhooks: list[WebhookResponse]
