"""Integration tests for API-key auth middleware/dependencies (T-4, FR-18, NFR-6)."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.api.deps import require_scopes
from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import AuthenticatedKey, generate_api_key
from notifyflow.db.models import ApiKey
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _insert_key(
    *,
    scopes: list[str],
    active: bool = True,
    expires_delta: timedelta | None = None,
    name: str = "test-key",
) -> tuple[str, str]:
    raw_key, key_prefix, key_hash = generate_api_key()
    key_id = generate_id("key")
    now = utc_now()
    expires_at = (now + expires_delta) if expires_delta is not None else None

    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            session.add(
                ApiKey(
                    id=key_id,
                    name=name,
                    key_prefix=key_prefix,
                    key_hash=key_hash,
                    scopes=scopes,
                    active=active,
                    expires_at=expires_at,
                    created_at=now,
                )
            )
    finally:
        await engine.dispose()
    return key_id, raw_key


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


def _build_protected_app() -> FastAPI:
    app = create_app()

    @app.get("/_test/producer")
    async def _producer(
        key: Annotated[AuthenticatedKey, Depends(require_scopes("producer"))],
    ) -> dict[str, str]:
        return {"key_id": key.id}

    @app.get("/_test/admin")
    async def _admin(
        key: Annotated[AuthenticatedKey, Depends(require_scopes("admin"))],
    ) -> dict[str, str]:
        return {"key_id": key.id}

    return app


@pytest.mark.integration
async def test_auth_accepts_valid_key_via_x_api_key_and_bearer() -> None:
    key_id, raw_key = await _insert_key(scopes=["producer"])
    try:
        app = _build_protected_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r1 = await client.get("/_test/producer", headers={"X-API-Key": raw_key})
            assert r1.status_code == 200
            assert r1.json() == {"key_id": key_id}

            r2 = await client.get(
                "/_test/producer",
                headers={"Authorization": f"Bearer {raw_key}"},
            )
            assert r2.status_code == 200
            assert r2.json() == {"key_id": key_id}

            # Health & ready remain public
            assert (await client.get("/health")).status_code == 200
            assert (await client.get("/ready")).status_code == 200
    finally:
        await _delete_keys([key_id])


@pytest.mark.integration
async def test_auth_rejects_missing_invalid_revoked_and_expired_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    revoked_id, revoked_raw = await _insert_key(scopes=["producer"], active=False)
    expired_id, expired_raw = await _insert_key(
        scopes=["producer"],
        expires_delta=timedelta(seconds=-60),
    )
    bogus_raw = "nf_live_does_not_exist_12345678901234567890"
    caplog.set_level(logging.INFO)
    try:
        app = _build_protected_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            for headers in (
                {},
                {"X-API-Key": bogus_raw},
                {"X-API-Key": revoked_raw},
                {"X-API-Key": expired_raw},
            ):
                resp = await client.get("/_test/producer", headers=headers)
                assert resp.status_code == 401
                assert resp.json()["error"]["code"] == "UNAUTHORIZED"
                assert resp.json()["error"]["request_id"] == resp.headers["x-request-id"]

        # Raw keys must never appear in logs
        logs = caplog.text
        assert bogus_raw not in logs
        assert revoked_raw not in logs
        assert expired_raw not in logs
    finally:
        await _delete_keys([revoked_id, expired_id])


@pytest.mark.integration
async def test_auth_enforces_scopes_and_admin_override() -> None:
    prod_id, prod_raw = await _insert_key(scopes=["producer"])
    admin_id, admin_raw = await _insert_key(scopes=["admin"])
    try:
        app = _build_protected_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            forbidden = await client.get("/_test/admin", headers={"X-API-Key": prod_raw})
            assert forbidden.status_code == 403
            assert forbidden.json()["error"]["code"] == "FORBIDDEN"

            ok_admin = await client.get("/_test/admin", headers={"X-API-Key": admin_raw})
            assert ok_admin.status_code == 200

            ok_override = await client.get("/_test/producer", headers={"X-API-Key": admin_raw})
            assert ok_override.status_code == 200
    finally:
        await _delete_keys([prod_id, admin_id])


@pytest.mark.integration
async def test_raw_api_key_is_never_stored_in_postgres() -> None:
    key_id, raw_key = await _insert_key(scopes=["producer"])
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            row = await session.get(ApiKey, key_id)
            assert row is not None
            assert row.key_hash != raw_key
            assert raw_key not in row.key_prefix
            assert raw_key not in row.name
    finally:
        await engine.dispose()
        await _delete_keys([key_id])
