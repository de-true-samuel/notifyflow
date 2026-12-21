"""Unit tests for SSRF validation and Fernet secret encryption (T-22, FR-16, NFR-6)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from cryptography.fernet import Fernet, InvalidToken

from notifyflow.core.errors import AppError
from notifyflow.core.security import decrypt_secret, encrypt_secret, generate_webhook_secret
from notifyflow.core.ssrf import validate_webhook_url


def _fake_resolver(mapping: dict[str, list[str]]) -> Callable[[str], list[str]]:
    def _resolve(host: str) -> list[str]:
        return mapping.get(host, ["93.184.216.34"])

    return _resolve


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/hook",
        "https://127.0.0.1/hook",
        "https://[::1]/hook",
        "http://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://172.16.0.5/internal",
        "https://192.168.1.10/internal",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "https://user:pass@example.com/hook",
        "https://localhost/hook",
    ],
)
def test_ssrf_blocks_private_loopback_metadata_and_bad_schemes(bad_url: str) -> None:
    resolver = _fake_resolver({"localhost": ["127.0.0.1"]})
    with pytest.raises(AppError) as exc_info:
        validate_webhook_url(
            bad_url,
            app_env="production",
            allowed_private_hosts=frozenset(),
            resolver=resolver,
        )
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "SSRF_BLOCKED"


@pytest.mark.unit
def test_ssrf_blocks_http_in_production_and_allows_public_https() -> None:
    resolver = _fake_resolver({"merchant.example": ["93.184.216.34"]})

    with pytest.raises(AppError) as exc_info:
        validate_webhook_url(
            "http://merchant.example/hook",
            app_env="production",
            allowed_private_hosts=frozenset(),
            resolver=resolver,
        )
    assert exc_info.value.code == "SSRF_BLOCKED"

    ok = validate_webhook_url(
        "https://merchant.example/hook",
        app_env="production",
        allowed_private_hosts=frozenset(),
        resolver=resolver,
    )
    assert ok == "https://merchant.example/hook"


@pytest.mark.unit
def test_ssrf_dev_allow_list_only_works_outside_production() -> None:
    resolver = _fake_resolver({"webhook-sink": ["172.18.0.10"]})

    allowed = validate_webhook_url(
        "http://webhook-sink:8090/hook",
        app_env="development",
        allowed_private_hosts=frozenset({"webhook-sink"}),
        resolver=resolver,
    )
    assert allowed == "http://webhook-sink:8090/hook"

    with pytest.raises(AppError) as exc_info:
        validate_webhook_url(
            "http://webhook-sink:8090/hook",
            app_env="production",
            allowed_private_hosts=frozenset({"webhook-sink"}),
            resolver=resolver,
        )
    assert exc_info.value.code == "SSRF_BLOCKED"


@pytest.mark.unit
def test_ssrf_blocks_hostname_when_any_resolved_ip_is_private() -> None:
    resolver = _fake_resolver({"evil.example": ["93.184.216.34", "10.0.0.5"]})
    with pytest.raises(AppError) as exc_info:
        validate_webhook_url(
            "https://evil.example/hook",
            app_env="production",
            allowed_private_hosts=frozenset(),
            resolver=resolver,
        )
    assert exc_info.value.code == "SSRF_BLOCKED"


@pytest.mark.unit
def test_fernet_secret_encrypt_decrypt_round_trip_and_wrong_key() -> None:
    key1 = Fernet.generate_key().decode()
    key2 = Fernet.generate_key().decode()
    secret = generate_webhook_secret()

    assert secret.startswith("whsec_")
    ciphertext = encrypt_secret(secret, key1)
    assert secret not in ciphertext
    assert decrypt_secret(ciphertext, key1) == secret

    with pytest.raises(InvalidToken):
        decrypt_secret(ciphertext, key2)
