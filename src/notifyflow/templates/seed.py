"""Default v1 templates, idempotent seeding, and version resolution (T-11, FR-7)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from notifyflow.core.clock import utc_now
from notifyflow.core.errors import NotFoundError
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Template
from notifyflow.schemas.templates import TemplateListResponse, TemplateSummary


@dataclass(frozen=True, slots=True)
class DefaultTemplateSpec:
    """Immutable definition for a seeded v1 template."""

    name: str
    version: int
    channel: str
    subject: str | None
    body: str


DEFAULT_TEMPLATES: tuple[DefaultTemplateSpec, ...] = (
    DefaultTemplateSpec(
        name="order_confirmation",
        version=1,
        channel="email",
        subject="Order {{ order_id }} confirmed",
        body=(
            "<h1>Order Confirmed</h1>"
            "<p>Your order <strong>{{ order_id }}</strong> for "
            "{{ amount }} {{ currency }} has been received.</p>"
        ),
    ),
    DefaultTemplateSpec(
        name="order_created",
        version=1,
        channel="push",
        subject="New Order {{ order_id }}",
        body="Order {{ order_id }} placed for {{ amount }} {{ currency }}.",
    ),
    DefaultTemplateSpec(
        name="payment_failed",
        version=1,
        channel="email",
        subject="Payment failed for order {{ order_id }}",
        body=(
            "<h1>Payment Failed</h1>"
            "<p>We could not process payment for order <strong>{{ order_id }}</strong>. "
            "Reason: {{ reason }}.</p>"
        ),
    ),
    DefaultTemplateSpec(
        name="payment_failed",
        version=1,
        channel="sms",
        subject=None,
        body="NotifyFlow: Payment failed for order {{ order_id }}. Reason: {{ reason }}.",
    ),
    DefaultTemplateSpec(
        name="payment_completed",
        version=1,
        channel="email",
        subject="Payment received for order {{ order_id }}",
        body=(
            "<h1>Payment Received</h1>"
            "<p>Payment of {{ amount }} {{ currency }} for order "
            "<strong>{{ order_id }}</strong> succeeded.</p>"
        ),
    ),
    DefaultTemplateSpec(
        name="payment_completed",
        version=1,
        channel="sms",
        subject=None,
        body="NotifyFlow: Payment {{ amount }} {{ currency }} received for {{ order_id }}.",
    ),
    DefaultTemplateSpec(
        name="reminder",
        version=1,
        channel="email",
        subject="Reminder: {{ title }}",
        body="<p>{{ message }}</p>",
    ),
)


async def seed_default_templates(session: AsyncSession) -> int:
    """Idempotently insert missing default v1 templates; returns number inserted."""
    now = utc_now()
    inserted = 0
    for spec in DEFAULT_TEMPLATES:
        stmt = (
            pg_insert(Template)
            .values(
                id=generate_id("tpl"),
                name=spec.name,
                version=spec.version,
                channel=spec.channel,
                subject=spec.subject,
                body=spec.body,
                is_active=True,
                created_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_templates_name_version_channel")
            .returning(Template.id)
        )
        if (await session.execute(stmt)).scalar_one_or_none() is not None:
            inserted += 1
    return inserted


async def resolve_template(
    session: AsyncSession,
    *,
    name: str,
    channel: str,
    version: int | None = None,
) -> Template:
    """Resolve an immutable template row (explicit version or latest active version)."""
    stmt = select(Template).where(
        Template.name == name,
        Template.channel == channel,
    )
    if version is not None:
        stmt = stmt.where(Template.version == version)
    else:
        stmt = stmt.where(Template.is_active.is_(True)).order_by(Template.version.desc()).limit(1)

    template = (await session.execute(stmt)).scalar_one_or_none()
    if template is None:
        raise NotFoundError(
            code="TEMPLATE_NOT_FOUND",
            message=f"Template {name!r} (channel={channel!r}, version={version!r}) not found.",
            details={"name": name, "channel": channel, "version": version},
        )
    return template


async def list_templates(
    session: AsyncSession,
    *,
    channel: str | None = None,
    name: str | None = None,
) -> TemplateListResponse:
    """List persisted templates with optional ``channel`` and ``name`` filters."""
    stmt = select(Template).order_by(
        Template.name.asc(),
        Template.channel.asc(),
        Template.version.desc(),
    )
    if channel is not None:
        stmt = stmt.where(Template.channel == channel)
    if name is not None:
        stmt = stmt.where(Template.name == name)

    rows = (await session.execute(stmt)).scalars().all()
    return TemplateListResponse(
        templates=[
            TemplateSummary(
                id=row.id,
                name=row.name,
                version=row.version,
                channel=row.channel,
                subject=row.subject,
                body=row.body,
                is_active=row.is_active,
                created_at=row.created_at,
            )
            for row in rows
        ]
    )
