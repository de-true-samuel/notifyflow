"""Unit tests for structured JSON logging & secret redaction (T-29, FR-21, NFR-6)."""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from notifyflow.core.config import Settings
from notifyflow.main import create_app
from notifyflow.observability.logging import (
    REDACTED,
    JsonLogFormatter,
    get_log_context,
    log_context,
    redact_mapping,
    redact_value,
)


@pytest.mark.unit
def test_json_formatter_emits_single_line_json_with_correlation_context() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="notifyflow.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Delivered notification %s",
        args=("ntf_123",),
        exc_info=None,
    )
    with log_context(
        request_id="req_abc",
        event_id="evt_123",
        notification_id="ntf_123",
        channel="email",
        provider="smtp",
        attempt=2,
        latency_ms=41,
    ):
        line = formatter.format(record)

    assert "\n" not in line
    payload = json.loads(line)
    assert payload["level"] == "INFO"
    assert payload["logger"] == "notifyflow.test"
    assert payload["message"] == "Delivered notification ntf_123"
    assert payload["timestamp"].endswith("+00:00") or payload["timestamp"].endswith("Z")
    assert payload["request_id"] == "req_abc"
    assert payload["event_id"] == "evt_123"
    assert payload["notification_id"] == "ntf_123"
    assert payload["channel"] == "email"
    assert payload["provider"] == "smtp"
    assert payload["attempt"] == 2
    assert payload["latency_ms"] == 41

    # Context restores cleanly after exit
    assert get_log_context() == {}


@pytest.mark.unit
def test_secret_redaction_masks_sensitive_keys_and_inline_tokens() -> None:
    nested = {
        "x-api-key": "nf_live_supersecret",
        "Authorization": "Bearer top-secret-token",
        "signing_secret": "whsec_raw_secret",
        "secret_ciphertext": "gAAAAAB...",
        "webhook_secret_encryption_key": "fernet-key-value",
        "nested": {
            "password": "db-password",
            "api_key": "nf_live_nested",
            "safe": "hello",
        },
    }
    redacted = redact_mapping(nested)
    assert redacted["x-api-key"] == REDACTED
    assert redacted["Authorization"] == REDACTED
    assert redacted["signing_secret"] == REDACTED
    assert redacted["secret_ciphertext"] == REDACTED
    assert redacted["webhook_secret_encryption_key"] == REDACTED
    assert redacted["nested"]["password"] == REDACTED
    assert redacted["nested"]["api_key"] == REDACTED
    assert redacted["nested"]["safe"] == "hello"

    assert "nf_live_supersecret" not in redact_value("leaked key nf_live_supersecret here")
    assert "my_bearer_tok" not in redact_value("Authorization: Bearer my_bearer_tok")
    assert REDACTED in redact_value("nf_live_abc123XYZ")


@pytest.mark.unit
def test_json_formatter_redacts_message_and_extra_fields() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="notifyflow.security",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="Failed auth with nf_live_leaked_key_999",
        args=(),
        exc_info=None,
    )
    record.headers = {"x-api-key": "raw_key", "user-agent": "pytest"}
    record.signing_secret = "whsec_raw"

    payload = json.loads(formatter.format(record))
    assert "nf_live_leaked_key_999" not in payload["message"]
    assert payload["headers"]["x-api-key"] == REDACTED
    assert payload["headers"]["user-agent"] == "pytest"
    assert payload["signing_secret"] == REDACTED


@pytest.mark.unit
def test_middleware_propagates_request_id_and_logs_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(Settings(app_env="test", log_format="json", log_level="INFO"))
    with TestClient(app) as client:
        resp = client.get("/health", headers={"X-Request-ID": "req_custom_42"})
        assert resp.status_code == 200
        assert resp.headers["X-Request-ID"] == "req_custom_42"

        resp2 = client.get("/health")
        assert resp2.status_code == 200
        assert resp2.headers["X-Request-ID"].startswith("req_")

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    http_entries = [
        json.loads(line) for line in lines if json.loads(line).get("logger") == "notifyflow.http"
    ]
    assert len(http_entries) >= 2
    parsed = http_entries[0]
    assert parsed["request_id"] == "req_custom_42"
    assert parsed["status_code"] == 200
    assert parsed["path"] == "/health"
    assert isinstance(parsed["latency_ms"], int)
