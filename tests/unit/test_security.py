"""Unit tests for API-key generation, hashing, header parsing, and scopes (T-4, FR-18, NFR-6)."""

from __future__ import annotations

import pytest

from notifyflow.core.security import (
    API_KEY_PREFIX,
    AuthenticatedKey,
    extract_api_key,
    generate_api_key,
    has_required_scope,
    hash_api_key,
    validate_scopes,
    verify_api_key_hash,
)


@pytest.mark.unit
def test_generate_api_key_returns_prefixed_raw_key_prefix_and_sha256_hash() -> None:
    raw_key, key_prefix, key_hash = generate_api_key()

    assert raw_key.startswith(API_KEY_PREFIX)
    assert len(raw_key) >= len(API_KEY_PREFIX) + 32
    assert key_prefix == raw_key[:16]
    assert len(key_hash) == 64
    assert key_hash == hash_api_key(raw_key)
    assert raw_key not in key_hash
    assert raw_key not in key_prefix


@pytest.mark.unit
def test_verify_api_key_hash_uses_exact_match() -> None:
    raw_key, _, key_hash = generate_api_key()
    assert verify_api_key_hash(raw_key, key_hash) is True
    assert verify_api_key_hash(raw_key + "x", key_hash) is False
    assert verify_api_key_hash("wrong", key_hash) is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("x_api_key", "authorization", "expected"),
    [
        ("nf_live_header", None, "nf_live_header"),
        ("  nf_live_trim  ", None, "nf_live_trim"),
        (None, "Bearer nf_live_bearer", "nf_live_bearer"),
        (None, "bearer nf_live_lower", "nf_live_lower"),
        ("nf_live_first", "Bearer nf_live_second", "nf_live_first"),
        (None, "Basic dXNlcjpwYXNz", None),
        (None, "Bearer   ", None),
        ("   ", None, None),
        (None, None, None),
    ],
)
def test_extract_api_key_handles_supported_headers_and_precedence(
    x_api_key: str | None,
    authorization: str | None,
    expected: str | None,
) -> None:
    assert extract_api_key(x_api_key, authorization) == expected


@pytest.mark.unit
def test_has_required_scope_and_admin_override() -> None:
    assert has_required_scope(["producer"], ["producer"]) is True
    assert has_required_scope(["preferences"], ["producer"]) is False
    assert has_required_scope(["producer", "preferences"], ["preferences"]) is True
    assert has_required_scope(["admin"], ["producer"]) is True
    assert has_required_scope(["admin"], ["preferences"]) is True
    assert has_required_scope(["admin"], ["admin"]) is True
    assert has_required_scope([], ["producer"]) is False


@pytest.mark.unit
def test_validate_scopes_accepts_known_and_rejects_unknown() -> None:
    assert validate_scopes(["producer", "admin", "producer"]) == ["producer", "admin"]
    with pytest.raises(ValueError, match="Unsupported scope"):
        validate_scopes(["superuser"])
    with pytest.raises(ValueError, match="At least one scope"):
        validate_scopes([])


@pytest.mark.unit
def test_authenticated_key_never_exposes_raw_key_or_hash() -> None:
    key = AuthenticatedKey(
        id="key_01TEST",
        name="orders",
        key_prefix="nf_live_12345678",
        scopes=("producer",),
    )
    rendered = repr(key)
    assert "nf_live_12345678" in rendered
    assert "key_hash" not in rendered
    assert not hasattr(key, "raw_key")
    assert not hasattr(key, "key_hash")
