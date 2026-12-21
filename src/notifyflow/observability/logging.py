"""Structured single-line JSON logging with correlation IDs and secret redaction.

Traceability: T-29, FR-21, NFR-6.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

REDACTED = "[REDACTED]"

_LOG_CONTEXT: ContextVar[dict[str, Any] | None] = ContextVar("notifyflow_log_context", default=None)

_SENSITIVE_KEYS = frozenset(
    {
        "x-api-key",
        "authorization",
        "signing_secret",
        "secret_ciphertext",
        "secret",
        "password",
        "api_key",
        "webhook_secret_encryption_key",
    }
)

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_API_KEY_PATTERN = re.compile(r"\bnf_live_[A-Za-z0-9_\-]+\b")

_STANDARD_RECORD_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def get_log_context() -> dict[str, Any]:
    """Return a shallow copy of the current correlation log context."""
    current = _LOG_CONTEXT.get()
    return dict(current) if current else {}


@contextmanager
def log_context(**fields: Any) -> Iterator[None]:
    """Temporarily bind correlation fields for structured logs in this task."""
    merged = get_log_context()
    for key, value in fields.items():
        if value is not None:
            merged[key] = value
    token = _LOG_CONTEXT.set(merged)
    try:
        yield
    finally:
        _LOG_CONTEXT.reset(token)


def redact_value(value: Any) -> Any:
    """Recursively mask inline tokens inside strings and nested containers."""
    if isinstance(value, str):
        masked = _BEARER_PATTERN.sub(rf"\1{REDACTED}", value)
        return _API_KEY_PATTERN.sub(REDACTED, masked)
    if isinstance(value, Mapping):
        return redact_mapping(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    return value


def redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``data`` with sensitive keys and inline secrets masked."""
    cleaned: dict[str, Any] = {}
    for key, value in data.items():
        if str(key).lower() in _SENSITIVE_KEYS:
            cleaned[str(key)] = REDACTED
        else:
            cleaned[str(key)] = redact_value(value)
    return cleaned


class JsonLogFormatter(logging.Formatter):
    """Emit single-line UTC JSON log entries with correlation context & redaction."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
        payload: dict[str, Any] = {
            "timestamp": ts,
            "level": record.levelname,
            "logger": record.name,
            "message": redact_value(record.getMessage()),
        }

        for key, value in redact_mapping(get_log_context()).items():
            payload[key] = value

        extras: dict[str, Any] = {}
        for attr, value in record.__dict__.items():
            if attr not in _STANDARD_RECORD_ATTRS and not attr.startswith("_"):
                extras[attr] = value
        if extras:
            payload.update(redact_mapping(extras))

        if record.exc_info:
            payload["exception"] = redact_value(self.formatException(record.exc_info))
        if record.stack_info:
            payload["stack_info"] = redact_value(self.formatStack(record.stack_info))

        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure root logger with JSON (default) or readable text formatting."""
    root = logging.getLogger()
    root.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    handler.set_name("notifyflow")
    if log_format == "text":
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    else:
        handler.setFormatter(JsonLogFormatter())

    # Replace any prior NotifyFlow handler without stripping test/host capture handlers
    root.handlers = [h for h in root.handlers if h.get_name() != "notifyflow"]
    root.addHandler(handler)
