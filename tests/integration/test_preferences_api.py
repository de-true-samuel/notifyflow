"""Integration tests for GET/PUT /users/{user_id}/preferences (T-10, FR-6)."""

from __future__ import annotations

import pytest
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.core.security import create_api_key_record
from notifyflow.db.models import ApiKey, UserPreference
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app
from notifyflow.notifications.preferences import should_deliver_notification


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t10-test",
            scopes=list(scopes),
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _cleanup(user_ids: list[str], key_ids: list[str]) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if user_ids:
                await session.execute(
                    delete(UserPreference).where(UserPreference.user_id.in_(user_ids))
                )
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_put_and_get_preferences_upsert_idempotently_with_defaults() -> None:
    pref_id, pref_key = await _create_scoped_key("preferences")
    admin_id, admin_key = await _create_scoped_key("admin")
    user_id = f"usr_{generate_id('evt')}"
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            # Initial GET returns full default matrix (4 channels x 4 categories = 16)
            initial = await client.get(
                f"/users/{user_id}/preferences",
                headers={"X-API-Key": pref_key},
            )
            assert initial.status_code == 200
            init_body = initial.json()
            assert init_body["user_id"] == user_id
            assert init_body["default_policy"] == "allow_transactional"
            assert len(init_body["preferences"]) == 16
            assert all(p["is_default"] is True for p in init_body["preferences"])

            # PUT updates specific entries
            put_payload = {
                "preferences": [
                    {"channel": "sms", "category": "transactional", "enabled": False},
                    {"channel": "email", "category": "marketing", "enabled": True},
                ]
            }
            put_resp = await client.put(
                f"/users/{user_id}/preferences",
                json=put_payload,
                headers={"X-API-Key": pref_key},
            )
            assert put_resp.status_code == 200

            # Repeat PUT idempotently
            put_resp2 = await client.put(
                f"/users/{user_id}/preferences",
                json=put_payload,
                headers={"X-API-Key": admin_key},
            )
            assert put_resp2.status_code == 200

            by_key = {(p["channel"], p["category"]): p for p in put_resp2.json()["preferences"]}
            assert by_key[("sms", "transactional")]["enabled"] is False
            assert by_key[("sms", "transactional")]["is_default"] is False
            assert by_key[("email", "marketing")]["enabled"] is True
            assert by_key[("email", "marketing")]["is_default"] is False
            assert by_key[("email", "transactional")]["enabled"] is True
            assert by_key[("email", "transactional")]["is_default"] is True

        # Verify should_deliver_notification helper reads persisted prefs directly
        engine = create_engine(get_settings())
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                assert (
                    await should_deliver_notification(
                        session, user_id, "sms", "transactional", policy="allow_transactional"
                    )
                    is False
                )
                assert (
                    await should_deliver_notification(
                        session, user_id, "email", "marketing", policy="allow_transactional"
                    )
                    is True
                )
                assert (
                    await should_deliver_notification(
                        session, user_id, "email", "security", policy="deny_all"
                    )
                    is True
                )
        finally:
            await engine.dispose()
    finally:
        await _cleanup([user_id], [pref_id, admin_id])


@pytest.mark.integration
async def test_preferences_auth_and_validation_errors() -> None:
    pref_id, pref_key = await _create_scoped_key("preferences")
    prod_id, prod_key = await _create_scoped_key("producer")
    user_id = f"usr_{generate_id('evt')}"
    try:
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_unauth = await client.get(f"/users/{user_id}/preferences")
            assert r_unauth.status_code == 401
            assert r_unauth.json()["error"]["code"] == "UNAUTHORIZED"

            r_forb = await client.get(
                f"/users/{user_id}/preferences",
                headers={"X-API-Key": prod_key},
            )
            assert r_forb.status_code == 403
            assert r_forb.json()["error"]["code"] == "FORBIDDEN"

            r_bad_channel = await client.put(
                f"/users/{user_id}/preferences",
                json={
                    "preferences": [{"channel": "fax", "category": "marketing", "enabled": True}]
                },
                headers={"X-API-Key": pref_key},
            )
            assert r_bad_channel.status_code == 422
            assert r_bad_channel.json()["error"]["code"] == "VALIDATION_ERROR"

            r_sec_off = await client.put(
                f"/users/{user_id}/preferences",
                json={
                    "preferences": [{"channel": "email", "category": "security", "enabled": False}]
                },
                headers={"X-API-Key": pref_key},
            )
            assert r_sec_off.status_code == 422
            assert r_sec_off.json()["error"]["code"] == "VALIDATION_ERROR"
    finally:
        await _cleanup([user_id], [pref_id, prod_id])
