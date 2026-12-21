"""Unit tests for Task T-1: health endpoint, error envelope, UTC clock, and prefixed ULIDs.

Traceability: NFR-5, NFR-10, T-1.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from notifyflow.core.clock import ensure_utc, format_utc_iso, utc_now
from notifyflow.core.errors import AppError, ConflictError, NotFoundError
from notifyflow.core.ids import (
    ID_PREFIXES,
    generate_id,
    generate_ulid,
)
from notifyflow.main import create_app

ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


@pytest.mark.unit
def test_health_endpoint_returns_ok_and_version() -> None:
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}
    assert response.headers["x-request-id"].startswith("req_")


@pytest.mark.unit
def test_health_endpoint_echoes_provided_request_id() -> None:
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/health", headers={"X-Request-ID": "req_custom_123"})

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "req_custom_123"


@pytest.mark.unit
def test_unknown_route_returns_standard_error_envelope() -> None:
    app = create_app()
    with TestClient(app) as client:
        response = client.get("/does-not-exist", headers={"X-Request-ID": "req_404_test"})

    assert response.status_code == 404
    body = response.json()
    assert set(body.keys()) == {"error"}
    assert body["error"]["code"] == "NOT_FOUND"
    assert isinstance(body["error"]["message"], str)
    assert isinstance(body["error"]["details"], dict)
    assert body["error"]["request_id"] == "req_404_test"


@pytest.mark.unit
def test_domain_error_returns_standard_error_envelope() -> None:
    app: FastAPI = create_app()

    @app.get("/_test/not-found")
    def _raise_not_found() -> None:
        raise NotFoundError(
            code="EVENT_NOT_FOUND",
            message="Event evt_missing was not found.",
            details={"event_id": "evt_missing"},
        )

    @app.get("/_test/conflict")
    def _raise_conflict() -> None:
        raise ConflictError(
            code="EVENT_ID_CONFLICT",
            message="Event ID already exists with different payload.",
            details={"event_id": "evt_dup"},
        )

    @app.get("/_test/app-error")
    def _raise_app_error() -> None:
        raise AppError(
            status_code=422,
            code="INVALID_TIMESTAMP",
            message="Timestamp must include timezone info.",
        )

    with TestClient(app) as client:
        r1 = client.get("/_test/not-found")
        assert r1.status_code == 404
        assert r1.json()["error"] == {
            "code": "EVENT_NOT_FOUND",
            "message": "Event evt_missing was not found.",
            "details": {"event_id": "evt_missing"},
            "request_id": r1.headers["x-request-id"],
        }

        r2 = client.get("/_test/conflict")
        assert r2.status_code == 409
        assert r2.json()["error"]["code"] == "EVENT_ID_CONFLICT"

        r3 = client.get("/_test/app-error")
        assert r3.status_code == 422
        assert r3.json()["error"]["code"] == "INVALID_TIMESTAMP"


@pytest.mark.unit
def test_validation_error_returns_standard_error_envelope() -> None:
    app = create_app()

    @app.get("/_test/validate/{item_id}")
    def _validate(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    with TestClient(app) as client:
        response = client.get("/_test/validate/not-an-int")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["request_id"] == response.headers["x-request-id"]
    assert "errors" in error["details"]


@pytest.mark.unit
def test_unhandled_exception_returns_safe_500_envelope() -> None:
    app = create_app()

    @app.get("/_test/boom")
    def _boom() -> None:
        raise RuntimeError("secret-internal-database-password")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/_test/boom")

    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert "secret-internal-database-password" not in body["error"]["message"]
    assert body["error"]["request_id"] == response.headers["x-request-id"]


@pytest.mark.unit
def test_utc_now_is_timezone_aware_utc() -> None:
    now = utc_now()
    assert now.tzinfo == UTC
    assert now.utcoffset() == timedelta(0)


@pytest.mark.unit
def test_ensure_utc_normalizes_aware_datetimes_and_strings() -> None:
    plus_one = timezone(timedelta(hours=1))
    aware = datetime(2026, 8, 25, 18, 0, 0, tzinfo=plus_one)

    result = ensure_utc(aware)
    assert result.tzinfo == UTC
    assert result == datetime(2026, 8, 25, 17, 0, 0, tzinfo=UTC)
    assert format_utc_iso(aware) == "2026-08-25T17:00:00Z"

    parsed = ensure_utc("2026-08-25T18:00:00+01:00")
    assert parsed == datetime(2026, 8, 25, 17, 0, 0, tzinfo=UTC)

    parsed_z = ensure_utc("2026-08-25T17:00:00Z")
    assert parsed_z == datetime(2026, 8, 25, 17, 0, 0, tzinfo=UTC)


@pytest.mark.unit
@pytest.mark.parametrize(
    "value",
    [
        datetime(2026, 8, 25, 17, 0, 0),
        "2026-08-25T17:00:00",
        "not-a-timestamp",
    ],
)
def test_ensure_utc_rejects_naive_or_invalid_datetimes(value: datetime | str) -> None:
    with pytest.raises(ValueError):
        ensure_utc(value)


@pytest.mark.unit
def test_generate_id_uses_valid_prefixes_and_ulid_format() -> None:
    for prefix in ("evt", "ntf", "att", "whk", "tpl", "key", "out", "req"):
        assert prefix in ID_PREFIXES
        generated = generate_id(prefix)
        assert generated.startswith(f"{prefix}_")
        ulid_part = generated.split("_", maxsplit=1)[1]
        assert ULID_RE.match(ulid_part), f"Invalid ULID format: {ulid_part}"


@pytest.mark.unit
def test_generate_id_rejects_unknown_prefix() -> None:
    with pytest.raises(ValueError, match="Unsupported ID prefix"):
        generate_id("bad")


@pytest.mark.unit
def test_generate_ulid_is_sortable_by_time_and_unique_in_burst() -> None:
    older = generate_ulid(timestamp_ms=1_700_000_000_000)
    newer = generate_ulid(timestamp_ms=1_700_000_000_001)
    assert older < newer

    burst = [generate_id("evt") for _ in range(200)]
    assert len(set(burst)) == 200
    assert burst == sorted(burst)
