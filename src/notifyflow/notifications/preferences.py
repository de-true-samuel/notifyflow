"""User notification preference CRUD and evaluation logic (T-10, FR-6, ADR-005)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import utc_now
from notifyflow.db.models import UserPreference
from notifyflow.schemas.preferences import (
    ALL_CATEGORIES,
    ALL_CHANNELS,
    EffectivePreference,
    PreferenceItem,
    PreferencePolicy,
    UserPreferencesResponse,
)


def default_enabled_for(category: str, policy: PreferencePolicy) -> bool:
    """Return default delivery allowance when no explicit preference row exists."""
    if category == "security":
        return True
    if policy == "allow_all":
        return True
    if policy == "deny_all":
        return False
    # allow_transactional: allow transactional & reminder; marketing is opt-in
    return category != "marketing"


def is_notification_allowed(
    channel: str,
    category: str,
    explicit_enabled: bool | None,
    policy: PreferencePolicy,
) -> bool:
    """Evaluate whether a notification is allowed (security is always mandatory)."""
    _ = channel
    if category == "security":
        return True
    if explicit_enabled is not None:
        return explicit_enabled
    return default_enabled_for(category, policy)


async def get_user_preferences(
    session: AsyncSession,
    user_id: str,
    *,
    policy: PreferencePolicy,
) -> UserPreferencesResponse:
    """Return the complete effective preference matrix for ``user_id``."""
    rows = (
        (await session.execute(select(UserPreference).where(UserPreference.user_id == user_id)))
        .scalars()
        .all()
    )
    stored = {(row.channel, row.category): row for row in rows}

    effective: list[EffectivePreference] = []
    for channel in ALL_CHANNELS:
        for category in ALL_CATEGORIES:
            row = stored.get((channel, category))
            if row is not None:
                effective.append(
                    EffectivePreference(
                        channel=channel,
                        category=category,
                        enabled=True if category == "security" else row.enabled,
                        is_default=False,
                        updated_at=row.updated_at,
                    )
                )
            else:
                effective.append(
                    EffectivePreference(
                        channel=channel,
                        category=category,
                        enabled=default_enabled_for(category, policy),
                        is_default=True,
                        updated_at=None,
                    )
                )

    return UserPreferencesResponse(
        user_id=user_id,
        default_policy=policy,
        preferences=effective,
    )


async def upsert_user_preferences(
    session: AsyncSession,
    user_id: str,
    items: Sequence[PreferenceItem],
    *,
    policy: PreferencePolicy,
) -> UserPreferencesResponse:
    """Idempotently upsert preference entries and return the effective matrix."""
    now = utc_now()
    # Deduplicate same (channel, category) within one request (last write wins)
    deduped = {(item.channel, item.category): item for item in items}

    async with session.begin():
        for item in deduped.values():
            stmt = (
                pg_insert(UserPreference)
                .values(
                    user_id=user_id,
                    channel=item.channel,
                    category=item.category,
                    enabled=item.enabled,
                    updated_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["user_id", "channel", "category"],
                    set_={"enabled": item.enabled, "updated_at": now},
                )
            )
            await session.execute(stmt)

    return await get_user_preferences(session, user_id, policy=policy)


async def should_deliver_notification(
    session: AsyncSession,
    user_id: str,
    channel: str,
    category: str,
    *,
    policy: PreferencePolicy,
) -> bool:
    """Evaluate persisted preference for fan-out and pre-send dual-check (ADR-005)."""
    if category == "security":
        return True
    row = await session.get(UserPreference, (user_id, channel, category))
    explicit = row.enabled if row is not None else None
    return is_notification_allowed(channel, category, explicit, policy)
