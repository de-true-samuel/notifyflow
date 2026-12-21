"""Integration tests for GET/POST/DELETE /webhooks (T-22, FR-16, NFR-6)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy import delete

from notifyflow.core.config import Settings, get_settings
from notifyflow.core.security import create_api_key_record, decrypt_secret
from notifyflow.db.models import ApiKey, WebhookEndpoint
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.main import create_app


async def _create_scoped_key(*scopes: str) -> tuple[str, str]:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, raw_key = await create_api_key_record(
            factory,
            name="t22-test",
            scopes=list(scopes),
        )
        assert raw_key is not None
        return key_meta.id, raw_key
    finally:
        await engine.dispose()


async def _cleanup(webhook_ids: list[str], key_ids: list[str]) -> None:
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        async with factory() as session, session.begin():
            if webhook_ids:
                await session.execute(
                    delete(WebhookEndpoint).where(WebhookEndpoint.id.in_(webhook_ids))
                )
            if key_ids:
                await session.execute(delete(ApiKey).where(ApiKey.id.in_(key_ids)))
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_webhook_crud_returns_secret_once_encrypts_at_rest_and_soft_deletes() -> None:
    pref_id, pref_key = await _create_scoped_key("preferences")
    prod_id, prod_key = await _create_scoped_key("producer")
    fernet_key = Fernet.generate_key().decode()
    base = get_settings()
    settings = Settings(
        app_env="development",
        database_url=base.database_url,
        redis_url=base.redis_url,
        webhook_secret_encryption_key=fernet_key,
        webhook_allowed_private_hosts="localhost,127.0.0.1,webhook-sink",
    )
    created_ids: list[str] = []
    try:
        app = create_app(settings)
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
        ):
            r_unauth = await client.get("/webhooks")
            assert r_unauth.status_code == 401

            r_forb = await client.get("/webhooks", headers={"X-API-Key": prod_key})
            assert r_forb.status_code == 403

            r_create = await client.post(
                "/webhooks",
                json={
                    "user_id": "usr_whk_1",
                    "url": "http://webhook-sink:8090/hook",
                    "event_types": ["payment.completed"],
                    "rate_limit_per_min": 30,
                },
                headers={"X-API-Key": pref_key},
            )
            assert r_create.status_code == 201
            created = r_create.json()
            whk_id = created["id"]
            raw_secret = created["signing_secret"]
            created_ids.append(whk_id)
            assert whk_id.startswith("whk_")
            assert raw_secret.startswith("whsec_")
            assert created["active"] is True

            # Verify DB stores ciphertext, never plaintext secret
            engine = create_engine(settings)
            factory = create_session_factory(engine)
            try:
                async with factory() as session:
                    row = await session.get(WebhookEndpoint, whk_id)
                    assert row is not None
                    assert raw_secret not in row.secret_ciphertext
                    assert decrypt_secret(row.secret_ciphertext, fernet_key) == raw_secret
            finally:
                await engine.dispose()

            # GET never returns signing_secret or secret_ciphertext
            r_list = await client.get("/webhooks", headers={"X-API-Key": pref_key})
            assert r_list.status_code == 200
            matched = next(item for item in r_list.json()["webhooks"] if item["id"] == whk_id)
            assert "signing_secret" not in matched
            assert "secret_ciphertext" not in matched

            # SSRF blocked at registration
            r_ssrf = await client.post(
                "/webhooks",
                json={
                    "user_id": "usr_whk_1",
                    "url": "http://169.254.169.254/latest/meta-data/",
                    "event_types": ["payment.completed"],
                },
                headers={"X-API-Key": pref_key},
            )
            assert r_ssrf.status_code == 422
            assert r_ssrf.json()["error"]["code"] == "SSRF_BLOCKED"

            # DELETE soft-deactivates
            r_del = await client.delete(f"/webhooks/{whk_id}", headers={"X-API-Key": pref_key})
            assert r_del.status_code == 204

            r_del_missing = await client.delete(
                "/webhooks/whk_missing",
                headers={"X-API-Key": pref_key},
            )
            assert r_del_missing.status_code == 404
            assert r_del_missing.json()["error"]["code"] == "WEBHOOK_NOT_FOUND"

        engine = create_engine(settings)
        factory = create_session_factory(engine)
        try:
            async with factory() as session:
                row = await session.get(WebhookEndpoint, whk_id)
                assert row is not None
                assert row.active is False
        finally:
            await engine.dispose()
    finally:
        await _cleanup(created_ids, [pref_id, prod_id])
