"""Integration tests for GET /ready against real PostgreSQL and Redis (T-2, NFR-9)."""

from __future__ import annotations

import pytest
from httpx2 import ASGITransport, AsyncClient

from notifyflow.core.config import Settings
from notifyflow.db.redis import check_redis_health, create_redis_client
from notifyflow.db.session import check_db_health, create_engine
from notifyflow.main import create_app


@pytest.mark.integration
async def test_ready_returns_200_against_real_postgres_and_redis() -> None:
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "redis": "ok"}


@pytest.mark.integration
async def test_health_checks_return_false_for_unreachable_endpoints() -> None:
    settings = Settings(
        database_url="postgresql+asyncpg://notifyflow:bad@127.0.0.1:59999/notifyflow",
        redis_url="redis://127.0.0.1:59998/0",
    )
    engine = create_engine(settings)
    redis_client = create_redis_client(settings)
    try:
        assert await check_db_health(engine) is False
        assert await check_redis_health(redis_client) is False
    finally:
        await engine.dispose()
        await redis_client.aclose()
