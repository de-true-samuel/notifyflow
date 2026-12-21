"""Integration tests for template seeding, resolution, and GET /templates (T-11, FR-7)."""

from __future__ import annotations

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, Template
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app
from notifyflow.templates.seed import (
    DEFAULT_TEMPLATES,
    resolve_template,
    seed_default_templates,
)


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t11-test",
            scopes=list(scopes),
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _delete_keys(key_ids: list[str]) -> None:
    if not key_ids:
        return
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_seed_default_templates_is_idempotent() -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
        async with factory() as session, session.begin():
            inserted_again = await seed_default_templates(session)
        assert inserted_again == 0

        # Resolve every seeded v1 template
        async with factory() as session:
            for spec in DEFAULT_TEMPLATES:
                tpl = await resolve_template(session, name=spec.name, channel=spec.channel)
                assert tpl.version == 1
                assert tpl.is_active is True
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_resolve_template_supports_explicit_version_and_latest_active() -> None:
    unique_name = f"test_tpl_{generate_id('tpl')}"
    tpl_v1 = generate_id("tpl")
    tpl_v2 = generate_id("tpl")
    now = utc_now()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                Template(
                    id=tpl_v1,
                    name=unique_name,
                    version=1,
                    channel="email",
                    subject="v1",
                    body="body v1",
                    is_active=True,
                    created_at=now,
                )
            )
            session.add(
                Template(
                    id=tpl_v2,
                    name=unique_name,
                    version=2,
                    channel="email",
                    subject="v2",
                    body="body v2",
                    is_active=True,
                    created_at=now,
                )
            )

        async with factory() as session:
            latest = await resolve_template(session, name=unique_name, channel="email")
            assert latest.id == tpl_v2
            assert latest.version == 2

            pinned = await resolve_template(session, name=unique_name, channel="email", version=1)
            assert pinned.id == tpl_v1
            assert pinned.version == 1
    finally:
        async with factory() as session, session.begin():
            await session.execute(delete(Template).where(Template.id.in_([tpl_v1, tpl_v2])))
        await engine.dispose()


@pytest.mark.integration
async def test_get_templates_filters_and_enforces_admin_scope() -> None:
    admin_id, admin_key = await _create_scoped_key("admin")
    prod_id, prod_key = await _create_scoped_key("producer")
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)

        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_unauth = await client.get("/templates")
            assert r_unauth.status_code == 401

            r_forb = await client.get("/templates", headers={"X-API-Key": prod_key})
            assert r_forb.status_code == 403

            r_all = await client.get("/templates", headers={"X-API-Key": admin_key})
            assert r_all.status_code == 200
            items = r_all.json()["templates"]
            assert len(items) >= len(DEFAULT_TEMPLATES)

            r_filtered = await client.get(
                "/templates",
                params={"channel": "sms", "name": "payment_failed"},
                headers={"X-API-Key": admin_key},
            )
            assert r_filtered.status_code == 200
            filtered = r_filtered.json()["templates"]
            assert len(filtered) == 1
            assert filtered[0]["channel"] == "sms"
            assert filtered[0]["name"] == "payment_failed"
            assert filtered[0]["version"] == 1
    finally:
        await engine.dispose()
        await _delete_keys([admin_id, prod_id])
