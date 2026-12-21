"""Prometheus metrics registry and helper counters/histograms (T-30a, FR-22).

Exposes all required NotifyFlow metrics on ``GET /metrics`` in Prometheus text format.
"""

from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

REGISTRY = CollectorRegistry(auto_describe=True)

EVENTS_RECEIVED_TOTAL = Counter(
    "events_received_total",
    "Total incoming events received by the ingestion API.",
    ["event_type", "status"],
    registry=REGISTRY,
)

NOTIFICATIONS_CREATED_TOTAL = Counter(
    "notifications_created_total",
    "Total notifications created during event fan-out.",
    ["channel"],
    registry=REGISTRY,
)

NOTIFICATIONS_DELIVERED_TOTAL = Counter(
    "notifications_delivered_total",
    "Total notifications successfully delivered.",
    ["channel", "provider"],
    registry=REGISTRY,
)

NOTIFICATIONS_FAILED_TOTAL = Counter(
    "notifications_failed_total",
    "Total failed notification delivery attempts.",
    ["channel", "provider", "reason"],
    registry=REGISTRY,
)

NOTIFICATIONS_RETRIED_TOTAL = Counter(
    "notifications_retried_total",
    "Total notifications scheduled for retry.",
    ["channel", "provider"],
    registry=REGISTRY,
)

NOTIFICATIONS_DLQ_TOTAL = Counter(
    "notifications_dlq_total",
    "Total notifications moved to DEAD_LETTER / DLQ.",
    ["channel", "reason"],
    registry=REGISTRY,
)

DELIVERY_LATENCY_SECONDS = Histogram(
    "delivery_latency_seconds",
    "External provider delivery attempt latency in seconds.",
    ["channel", "provider"],
    registry=REGISTRY,
)

QUEUE_LATENCY_SECONDS = Histogram(
    "queue_latency_seconds",
    "Delay between notification enqueue and worker claim in seconds.",
    ["channel"],
    registry=REGISTRY,
)

PROVIDER_REQUESTS_TOTAL = Counter(
    "provider_requests_total",
    "Total outbound requests sent to notification providers.",
    ["channel", "provider", "status_code"],
    registry=REGISTRY,
)


def render_metrics() -> tuple[bytes, str]:
    """Serialize the NotifyFlow Prometheus registry in exposition text format."""
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
