"""Unit tests for W3C traceparent propagation (T-31, FR-23)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from notifyflow.core.config import Settings
from notifyflow.db.models import OutboxEvent
from notifyflow.events.outbox import _to_stream_fields
from notifyflow.main import create_app
from notifyflow.observability.logging import get_log_context
from notifyflow.observability.tracing import (
    child_traceparent,
    generate_traceparent,
    get_traceparent,
    inject_traceparent,
    parse_traceparent,
    trace_context,
)
from notifyflow.workers.base import StreamConsumer, StreamMessage

SAMPLE_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
SAMPLE_SPAN_ID = "00f067aa0ba902b7"
SAMPLE_TRACEPARENT = f"00-{SAMPLE_TRACE_ID}-{SAMPLE_SPAN_ID}-01"


@pytest.mark.unit
def test_parse_and_generate_w3c_traceparent() -> None:
    parsed = parse_traceparent(SAMPLE_TRACEPARENT)
    assert parsed is not None
    assert parsed.trace_id == SAMPLE_TRACE_ID
    assert parsed.span_id == SAMPLE_SPAN_ID
    assert parsed.flags == "01"

    # Reject invalid headers (malformed, all-zero trace/span IDs, wrong version)
    assert parse_traceparent("invalid") is None
    assert parse_traceparent(f"00-{'0' * 32}-{SAMPLE_SPAN_ID}-01") is None
    assert parse_traceparent(f"00-{SAMPLE_TRACE_ID}-{'0' * 16}-01") is None
    assert parse_traceparent(f"ff-{SAMPLE_TRACE_ID}-{SAMPLE_SPAN_ID}-01") is None

    generated = generate_traceparent()
    assert parse_traceparent(generated) is not None

    child = child_traceparent(SAMPLE_TRACEPARENT)
    child_parsed = parse_traceparent(child)
    assert child_parsed is not None
    assert child_parsed.trace_id == SAMPLE_TRACE_ID
    assert child_parsed.span_id != SAMPLE_SPAN_ID


@pytest.mark.unit
def test_trace_context_injects_into_outbox_and_propagates_to_stream_fields() -> None:
    payload: dict[str, Any] = {"event_id": "evt_1"}
    # No active context -> no-op
    assert get_traceparent() is None
    inject_traceparent(payload)
    assert "traceparent" not in payload

    with trace_context(SAMPLE_TRACEPARENT):
        inject_traceparent(payload)
        assert payload["traceparent"] == SAMPLE_TRACEPARENT
        ctx = get_log_context()
        assert ctx["trace_id"] == SAMPLE_TRACE_ID
        assert ctx["span_id"] == SAMPLE_SPAN_ID

    assert get_traceparent() is None
    assert get_log_context() == {}

    row = OutboxEvent(
        id="out_1",
        stream_name="events:ingest",
        message_type="event.ingested",
        entity_id="evt_1",
        payload=payload,
        created_at=datetime.now(UTC),
    )
    stream_fields = _to_stream_fields(row)
    assert stream_fields["traceparent"] == SAMPLE_TRACEPARENT


@pytest.mark.unit
async def test_stream_consumer_extracts_traceparent_and_creates_child_span() -> None:
    observed_ctx: dict[str, Any] = {}

    async def _handler(_msg: StreamMessage) -> None:
        observed_ctx.update(get_log_context())

    fake_redis: Any = MagicMock()

    async def _xack(*_args: Any, **_kwargs: Any) -> int:
        return 1

    fake_redis.xack = _xack
    consumer = StreamConsumer(
        redis_client=fake_redis,
        stream="events:ingest",
        group="event-processors",
        consumer_name="c1",
        handler=_handler,
    )
    await consumer._process_message(
        StreamMessage(
            message_id="1-0",
            fields={"event_id": "evt_trace_1", "traceparent": SAMPLE_TRACEPARENT},
        )
    )
    assert observed_ctx["trace_id"] == SAMPLE_TRACE_ID
    assert observed_ctx["span_id"] != SAMPLE_SPAN_ID
    assert observed_ctx["event_id"] == "evt_trace_1"
    assert get_log_context() == {}


@pytest.mark.unit
def test_http_middleware_traceparent_respects_otel_enabled_flag() -> None:
    disabled_app = create_app(Settings(app_env="test", otel_enabled=False))
    with TestClient(disabled_app) as client:
        r_off = client.get("/health", headers={"traceparent": SAMPLE_TRACEPARENT})
        assert r_off.status_code == 200
        assert "traceparent" not in r_off.headers

    enabled_app = create_app(Settings(app_env="test", otel_enabled=True))
    with TestClient(enabled_app) as client:
        r_on = client.get("/health", headers={"traceparent": SAMPLE_TRACEPARENT})
        assert r_on.status_code == 200
        child = parse_traceparent(r_on.headers["traceparent"])
        assert child is not None
        assert child.trace_id == SAMPLE_TRACE_ID
        assert child.span_id != SAMPLE_SPAN_ID

        r_gen = client.get("/health")
        assert r_gen.status_code == 200
        assert parse_traceparent(r_gen.headers["traceparent"]) is not None
