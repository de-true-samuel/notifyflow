"""API-key generation, SHA-256 hashing, header extraction, and RBAC auth (FR-18, NFR-6).

Raw API keys are NEVER stored in PostgreSQL or emitted in logs.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notifyflow.core.clock import ensure_utc, utc_now
from notifyflow.core.ids import generate_id
from notifyflow.db.models import ApiKey

API_KEY_PREFIX = "nf_live_"
WEBHOOK_SECRET_PREFIX = "whsec_"
VALID_SCOPES: frozenset[str] = frozenset({"producer", "preferences", "admin"})
ADMIN_SCOPE = "admin"


@dataclass(frozen=True, slots=True)
class AuthenticatedKey:
    """Safe representation of an authenticated API key (no raw key or hash)."""

    id: str
    name: str
    key_prefix: str
    scopes: tuple[str, ...]


def validate_scopes(scopes: Sequence[str]) -> list[str]:
    """Validate and deduplicate scopes while preserving input order."""
    if not scopes:
        raise ValueError("At least one scope is required.")
    deduped: list[str] = []
    for scope in scopes:
        if scope not in VALID_SCOPES:
            supported = ", ".join(sorted(VALID_SCOPES))
            raise ValueError(f"Unsupported scope {scope!r}. Expected one of: {supported}")
        if scope not in deduped:
            deduped.append(scope)
    return deduped


def hash_api_key(raw_key: str) -> str:
    """Return lowercase hex SHA-256 digest of a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_api_key_hash(raw_key: str, expected_hash: str) -> bool:
    """Constant-time verification of a raw API key against its SHA-256 hex digest."""
    computed = hash_api_key(raw_key)
    return hmac.compare_digest(computed, expected_hash)


def generate_webhook_secret() -> str:
    """Generate a high-entropy webhook HMAC signing secret."""
    return f"{WEBHOOK_SECRET_PREFIX}{secrets.token_urlsafe(32)}"


def encrypt_secret(plaintext: str, encryption_key: str) -> str:
    """Encrypt a secret at rest using Fernet symmetric authenticated encryption."""
    fernet = Fernet(encryption_key.encode("utf-8"))
    return fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_secret(ciphertext: str, encryption_key: str) -> str:
    """Decrypt a Fernet-encrypted secret back to plaintext."""
    fernet = Fernet(encryption_key.encode("utf-8"))
    return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")


def generate_api_key() -> tuple[str, str, str]:
    """Generate ``(raw_key, key_prefix, key_hash)`` for a new API key."""
    raw_key = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    return raw_key, raw_key[:16], hash_api_key(raw_key)


def extract_api_key(x_api_key: str | None, authorization: str | None) -> str | None:
    """Extract raw API key from headers (``X-API-Key`` takes precedence over Bearer)."""
    if x_api_key is not None:
        trimmed = x_api_key.strip()
        if trimmed:
            return trimmed

    if authorization is not None:
        parts = authorization.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1].strip()
            if token:
                return token

    return None


def has_required_scope(scopes: Sequence[str], required: Sequence[str]) -> bool:
    """Return True if ``scopes`` includes ``admin`` or any scope in ``required``."""
    scope_set = set(scopes)
    if ADMIN_SCOPE in scope_set:
        return True
    return any(req in scope_set for req in required)


async def authenticate_api_key(
    session_factory: async_sessionmaker[AsyncSession],
    raw_key: str,
    *,
    now: datetime | None = None,
) -> AuthenticatedKey | None:
    """Look up and validate an API key against PostgreSQL.

    Returns ``None`` if not found, inactive/revoked, expired, or hash mismatch.
    """
    if not raw_key:
        return None

    candidate_hash = hash_api_key(raw_key)
    checked_at = ensure_utc(now) if now is not None else utc_now()

    async with session_factory() as session:
        result = await session.execute(select(ApiKey).where(ApiKey.key_hash == candidate_hash))
        row = result.scalar_one_or_none()

    if row is None or not row.active:
        return None
    if row.expires_at is not None and ensure_utc(row.expires_at) <= checked_at:
        return None
    if not verify_api_key_hash(raw_key, row.key_hash):
        return None

    return AuthenticatedKey(
        id=row.id,
        name=row.name,
        key_prefix=row.key_prefix,
        scopes=tuple(row.scopes),
    )


async def create_api_key_record(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    name: str,
    scopes: Sequence[str],
    raw_key: str | None = None,
    expires_at: datetime | None = None,
) -> tuple[AuthenticatedKey, str | None]:
    """Persist a hashed API key record.

    Returns ``(AuthenticatedKey, generated_raw_key_or_none)``. When ``raw_key`` is
    provided externally (e.g., from an env var), ``None`` is returned as the second
    element so callers never echo env secrets accidentally.
    """
    validated_scopes = validate_scopes(scopes)
    generated_raw: str | None = None
    if raw_key is None:
        generated_raw, key_prefix, key_hash = generate_api_key()
    else:
        if not raw_key.strip():
            raise ValueError("Provided API key must not be blank.")
        key_prefix = raw_key[:16]
        key_hash = hash_api_key(raw_key)

    key_id = generate_id("key")
    created_at = utc_now()
    normalized_expiry = ensure_utc(expires_at) if expires_at is not None else None

    async with session_factory() as session, session.begin():
        session.add(
            ApiKey(
                id=key_id,
                name=name,
                key_prefix=key_prefix,
                key_hash=key_hash,
                scopes=validated_scopes,
                active=True,
                expires_at=normalized_expiry,
                created_at=created_at,
            )
        )

    return (
        AuthenticatedKey(
            id=key_id,
            name=name,
            key_prefix=key_prefix,
            scopes=tuple(validated_scopes),
        ),
        generated_raw,
    )
