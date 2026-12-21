"""Webhook endpoint CRUD service with SSRF checks and Fernet secret encryption."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import utc_now
from notifyflow.core.errors import NotFoundError
from notifyflow.core.ids import generate_id
from notifyflow.core.security import encrypt_secret, generate_webhook_secret
from notifyflow.core.ssrf import validate_webhook_url
from notifyflow.db.models import WebhookEndpoint
from notifyflow.schemas.webhooks import (
    WebhookCreatedResponse,
    WebhookCreateRequest,
    WebhookListResponse,
    WebhookResponse,
)


async def create_webhook(
    session: AsyncSession,
    data: WebhookCreateRequest,
    *,
    app_env: str,
    allowed_private_hosts: frozenset[str],
    encryption_key: str,
) -> WebhookCreatedResponse:
    """Validate URL, encrypt generated signing secret, and persist endpoint."""
    validated_url = validate_webhook_url(
        data.url,
        app_env=app_env,
        allowed_private_hosts=allowed_private_hosts,
    )
    raw_secret = generate_webhook_secret()
    ciphertext = encrypt_secret(raw_secret, encryption_key)
    whk_id = generate_id("whk")
    now = utc_now()

    async with session.begin():
        session.add(
            WebhookEndpoint(
                id=whk_id,
                user_id=data.user_id,
                url=validated_url,
                secret_ciphertext=ciphertext,
                event_types=data.event_types,
                rate_limit_per_min=data.rate_limit_per_min,
                active=True,
                created_at=now,
            )
        )

    return WebhookCreatedResponse(
        id=whk_id,
        user_id=data.user_id,
        url=validated_url,
        event_types=data.event_types,
        rate_limit_per_min=data.rate_limit_per_min,
        active=True,
        created_at=now,
        signing_secret=raw_secret,
    )


async def list_webhooks(session: AsyncSession) -> WebhookListResponse:
    """List all webhook endpoints without ever returning signing secrets or ciphertext."""
    stmt = select(WebhookEndpoint).order_by(WebhookEndpoint.created_at.desc())
    rows = (await session.execute(stmt)).scalars().all()
    return WebhookListResponse(
        webhooks=[
            WebhookResponse(
                id=row.id,
                user_id=row.user_id,
                url=row.url,
                event_types=list(row.event_types),
                rate_limit_per_min=row.rate_limit_per_min,
                active=row.active,
                created_at=row.created_at,
            )
            for row in rows
        ]
    )


async def deactivate_webhook(session: AsyncSession, webhook_id: str) -> None:
    """Soft-deactivate a webhook endpoint to preserve historical FK audit records."""
    async with session.begin():
        endpoint = await session.get(WebhookEndpoint, webhook_id, with_for_update=True)
        if endpoint is None:
            raise NotFoundError(
                code="WEBHOOK_NOT_FOUND",
                message=f"Webhook endpoint {webhook_id!r} was not found.",
                details={"webhook_id": webhook_id},
            )
        endpoint.active = False
