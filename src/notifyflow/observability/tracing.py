"""Lightweight zero-dependency W3C Trace Context (``traceparent``) propagation.

Traceability: T-31, FR-23.

Format: ``00-<32-hex trace_id>-<16-hex span_id>-<2-hex trace_flags>``
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterator, MutableMapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from notifyflow.observability.logging import log_context

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_TRACEPARENT_CTX: ContextVar[str | None] = ContextVar("notifyflow_traceparent", default=None)


@dataclass(frozen=True, slots=True)
class TraceParent:
    """Parsed W3C ``traceparent`` header fields."""

    trace_id: str
    span_id: str
    flags: str

    def format(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{self.flags}"


def parse_traceparent(header: str | None) -> TraceParent | None:
    """Parse and validate a W3C v00 ``traceparent`` string, or return ``None``."""
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if match is None:
        return None
    trace_id, span_id, flags = match.groups()
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return TraceParent(trace_id=trace_id, span_id=span_id, flags=flags)


def generate_traceparent(*, flags: str = "01") -> str:
    """Generate a new W3C ``traceparent`` with fresh random trace & span IDs."""
    return TraceParent(
        trace_id=secrets.token_hex(16),
        span_id=secrets.token_hex(8),
        flags=flags,
    ).format()


def child_traceparent(parent_header: str | None) -> str:
    """Create a child span preserving ``trace_id``, or start a new trace if invalid."""
    parsed = parse_traceparent(parent_header)
    if parsed is None:
        return generate_traceparent()
    return TraceParent(
        trace_id=parsed.trace_id,
        span_id=secrets.token_hex(8),
        flags=parsed.flags,
    ).format()


def get_traceparent() -> str | None:
    """Return the active ``traceparent`` in this async context, if any."""
    return _TRACEPARENT_CTX.get()


def inject_traceparent(target: MutableMapping[str, Any]) -> None:
    """Add ``traceparent`` to ``target`` mapping if tracing context is active."""
    active = _TRACEPARENT_CTX.get()
    if active is not None:
        target["traceparent"] = active


@contextmanager
def trace_context(header: str | None) -> Iterator[str | None]:
    """Bind a valid ``traceparent`` and matching ``trace_id``/``span_id`` log fields."""
    parsed = parse_traceparent(header)
    if parsed is None:
        yield None
        return

    normalized = parsed.format()
    token = _TRACEPARENT_CTX.set(normalized)
    with ExitStack() as stack:
        stack.enter_context(log_context(trace_id=parsed.trace_id, span_id=parsed.span_id))
        try:
            yield normalized
        finally:
            _TRACEPARENT_CTX.reset(token)
