"""Unit tests for GET /ready and route layering rules (T-2, NFR-9)."""

from __future__ import annotations

import ast
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from notifyflow.api.routes.health import get_db_health_check, get_redis_health_check
from notifyflow.main import create_app


def _make_check(result: bool) -> Callable[[], Awaitable[bool]]:
    async def _check() -> bool:
        return result

    return _check


@pytest.mark.unit
def test_ready_returns_200_when_db_and_redis_are_healthy() -> None:
    app = create_app()
    app.dependency_overrides[get_db_health_check] = lambda: _make_check(True)
    app.dependency_overrides[get_redis_health_check] = lambda: _make_check(True)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "redis": "ok"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("db_ok", "redis_ok", "expected_db", "expected_redis"),
    [
        (False, True, "error", "ok"),
        (True, False, "ok", "error"),
        (False, False, "error", "error"),
    ],
)
def test_ready_returns_503_when_dependency_is_unavailable(
    db_ok: bool,
    redis_ok: bool,
    expected_db: str,
    expected_redis: str,
) -> None:
    app = create_app()
    app.dependency_overrides[get_db_health_check] = lambda: _make_check(db_ok)
    app.dependency_overrides[get_redis_health_check] = lambda: _make_check(redis_ok)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "db": expected_db,
        "redis": expected_redis,
    }


@pytest.mark.unit
def test_health_route_does_not_import_sqlalchemy_or_redis() -> None:
    route_file = Path("src/notifyflow/api/routes/health.py")
    tree = ast.parse(route_file.read_text(encoding="utf-8"))

    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported_roots.add(node.module.split(".")[0])

    assert "sqlalchemy" not in imported_roots
    assert "redis" not in imported_roots
    assert "asyncpg" not in imported_roots
