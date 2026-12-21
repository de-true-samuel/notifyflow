"""Pydantic DTOs for user notification preferences (T-10, FR-6)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Channel = Literal["email", "webhook", "sms", "push"]
Category = Literal["transactional", "marketing", "security", "reminder"]
PreferencePolicy = Literal["allow_transactional", "allow_all", "deny_all"]

ALL_CHANNELS: tuple[Channel, ...] = ("email", "webhook", "sms", "push")
ALL_CATEGORIES: tuple[Category, ...] = ("transactional", "marketing", "security", "reminder")


class PreferenceItem(BaseModel):
    """Single preference entry submitted via ``PUT /users/{id}/preferences``."""

    model_config = ConfigDict(extra="forbid")

    channel: Channel
    category: Category
    enabled: bool

    @model_validator(mode="after")
    def reject_security_opt_out(self) -> PreferenceItem:
        if self.category == "security" and not self.enabled:
            raise ValueError("Mandatory 'security' notifications cannot be disabled.")
        return self


class PreferencesPutRequest(BaseModel):
    """Request body for ``PUT /users/{user_id}/preferences``."""

    model_config = ConfigDict(extra="forbid")

    preferences: list[PreferenceItem] = Field(min_length=1)


class EffectivePreference(BaseModel):
    """Effective preference state for a ``(channel, category)`` pair."""

    channel: Channel
    category: Category
    enabled: bool
    is_default: bool
    updated_at: datetime | None = None


class UserPreferencesResponse(BaseModel):
    """Response body for ``GET`` / ``PUT /users/{user_id}/preferences``."""

    user_id: str
    default_policy: PreferencePolicy
    preferences: list[EffectivePreference]
