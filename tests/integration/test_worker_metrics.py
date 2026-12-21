"""Unit & integration tests for FR-22 worker metrics & scrape server."""

from __future__ import annotations

from pathlib import Path

import httpx2
import pytest
from sqlalchemy import delete, select

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.ids import generate_id
from notifyflow.db.models import Event, Notification, OutboxEvent
from notifyflow.db.session import create_engine, create_session_factory
from notifyflow.events.processor import process_event
from notifyflow.notifications.rules import RuleEngine
from notifyflow.observability.metrics import (
    REGISTRY,
    start_worker_metrics_server,
)
from notifyflow.providers.base import MockChannelProvider
from notifyflow.templates.seed import seed_default_templates
from notifyflow.workers.delivery_worker import process_delivery


def _sample_value(metric_name: str, labels: dict[str, str]) -> float:
    val = REGISTRY.get_sample_value(metric_name, labels)
    return float(val) if val is not None else 0.0


@pytest.mark.unit
async def test_start_worker_metrics_server_serves_prometheus_text() -> None:
    server, _ = start_worker_metrics_server(0, addr="127.0.0.1")
    port = server.server_address[1]
    try:
        async with httpx2.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"http://127.0.0.1:{port}/metrics")
        assert resp.status_code == 200
        assert "text/plain" in resp.headers["content-type"]
        for name in (
            "notifications_created_total",
            "notifications_delivered_total",
            "notifications_failed_total",
            "notifications_retried_total",
            "notifications_dlq_total",
            "delivery_latency_seconds",
            "queue_latency_seconds",
            "provider_requests_total",
        ):
            assert name in resp.text
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.integration
async def test_event_fanout_and_delivery_worker_increment_all_fr22_metrics() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    rule_engine = RuleEngine.from_yaml(Path("config/rules/default.yaml"))
    evt_ok = generate_id("evt")
    evt_fail = generate_id("evt")
    evt_dlq = generate_id("evt")
    event_ids = [evt_ok, evt_fail, evt_dlq]

    created_before = _sample_value("notifications_created_total", {"channel": "email"})
    delivered_before = _sample_value(
        "notifications_delivered_total", {"channel": "email", "provider": "metrics_ok"}
    )
    retried_before = _sample_value(
        "notifications_retried_total", {"channel": "email", "provider": "metrics_500"}
    )
    failed_500_before = _sample_value(
        "notifications_failed_total",
        {"channel": "email", "provider": "metrics_500", "reason": "http_500"},
    )
    failed_400_before = _sample_value(
        "notifications_failed_total",
        {"channel": "email", "provider": "metrics_400", "reason": "bad_request"},
    )
    dlq_400_before = _sample_value(
        "notifications_dlq_total", {"channel": "email", "reason": "bad_request"}
    )
    req_200_before = _sample_value(
        "provider_requests_total",
        {"channel": "email", "provider": "metrics_ok", "status_code": "200"},
    )
    deliv_lat_before = _sample_value(
        "delivery_latency_seconds_count", {"channel": "email", "provider": "metrics_ok"}
    )
    queue_lat_before = _sample_value("queue_latency_seconds_count", {"channel": "email"})

    try:
        async with factory() as session, session.begin():
            await seed_default_templates(session)
            now = utc_now()
            for eid in event_ids:
                session.add(
                    Event(
                        id=eid,
                        event_type="order.created",
                        source="order-service",
                        subject_id="usr_metrics",
                        payload={
                            "order_id": f"ord_{eid[-6:]}",
                            "amount": 10,
                            "currency": "USD",
                            "recipient": {"email": "metrics@example.com"},
                        },
                        payload_hash="m" * 64,
                        occurred_at=now,
                        status="RECEIVED",
                        created_at=now,
                    )
                )

        for eid in event_ids:
            await process_event(
                factory,
                eid,
                rule_engine=rule_engine,
                preference_policy="allow_transactional",
            )

        assert (
            _sample_value("notifications_created_total", {"channel": "email"})
            >= created_before + 3.0
        )

        async with factory() as session:
            ntfs = {
                n.event_id: n.id
                for n in (
                    await session.execute(
                        select(Notification).where(
                            Notification.event_id.in_(event_ids),
                            Notification.channel == "email",
                        )
                    )
                )
                .scalars()
                .all()
            }

        # 1. Delivered
        await process_delivery(
            factory,
            ntfs[evt_ok],
            provider=MockChannelProvider(
                name="metrics_ok", channel="email", default_mode="success"
            ),
            preference_policy="allow_transactional",
        )
        # 2. Retryable 500 -> RETRYING
        await process_delivery(
            factory,
            ntfs[evt_fail],
            provider=MockChannelProvider(name="metrics_500", channel="email", default_mode="500"),
            preference_policy="allow_transactional",
        )
        # 3. Permanent 400 -> DEAD_LETTER
        await process_delivery(
            factory,
            ntfs[evt_dlq],
            provider=MockChannelProvider(name="metrics_400", channel="email", default_mode="400"),
            preference_policy="allow_transactional",
        )

        assert (
            _sample_value(
                "notifications_delivered_total", {"channel": "email", "provider": "metrics_ok"}
            )
            == delivered_before + 1.0
        )
        assert (
            _sample_value(
                "notifications_retried_total", {"channel": "email", "provider": "metrics_500"}
            )
            == retried_before + 1.0
        )
        assert (
            _sample_value(
                "notifications_failed_total",
                {"channel": "email", "provider": "metrics_500", "reason": "http_500"},
            )
            == failed_500_before + 1.0
        )
        assert (
            _sample_value(
                "notifications_failed_total",
                {"channel": "email", "provider": "metrics_400", "reason": "bad_request"},
            )
            == failed_400_before + 1.0
        )
        assert (
            _sample_value("notifications_dlq_total", {"channel": "email", "reason": "bad_request"})
            == dlq_400_before + 1.0
        )
        assert (
            _sample_value(
                "provider_requests_total",
                {"channel": "email", "provider": "metrics_ok", "status_code": "200"},
            )
            == req_200_before + 1.0
        )
        assert (
            _sample_value(
                "delivery_latency_seconds_count", {"channel": "email", "provider": "metrics_ok"}
            )
            == deliv_lat_before + 1.0
        )
        assert (
            _sample_value("queue_latency_seconds_count", {"channel": "email"})
            >= queue_lat_before + 3.0
        )
    finally:
        async with factory() as session, session.begin():
            ntf_ids = list(
                (
                    await session.execute(
                        select(Notification.id).where(Notification.event_id.in_(event_ids))
                    )
                )
                .scalars()
                .all()
            )
            if ntf_ids:
                await session.execute(delete(OutboxEvent).where(OutboxEvent.entity_id.in_(ntf_ids)))
            await session.execute(delete(Notification).where(Notification.event_id.in_(event_ids)))
            await session.execute(delete(Event).where(Event.id.in_(event_ids)))
        await engine.dispose()
