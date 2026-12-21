"""Runnable HTTP demo script exercising a live NotifyFlow API stack (T-33).

Usage:
    NOTIFYFLOW_PRODUCER_KEY=nf_live_... NOTIFYFLOW_ADMIN_KEY=nf_live_... \
        uv run python scripts/demo.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid
from typing import Any

import httpx2


def _print_step(title: str, status: int, body: Any) -> None:
    print(f"\n=== {title} (HTTP {status}) ===")
    if isinstance(body, str):
        print(body[:400])
    else:
        print(json.dumps(body, indent=2, default=str))


async def run_demo() -> int:
    base_url = os.environ.get("NOTIFYFLOW_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    producer_key = os.environ.get("NOTIFYFLOW_PRODUCER_KEY", "")
    admin_key = os.environ.get("NOTIFYFLOW_ADMIN_KEY", "")

    if not producer_key or not admin_key:
        print(
            "Set NOTIFYFLOW_PRODUCER_KEY and NOTIFYFLOW_ADMIN_KEY environment variables first.\n"
            "Generate keys with: "
            "uv run python scripts/create_api_key.py --name demo --scopes admin",
            file=sys.stderr,
        )
        return 2

    event_id = f"evt_demo_{uuid.uuid4().hex[:12]}"
    event_payload = {
        "event_id": event_id,
        "event_type": "order.created",
        "source": "demo-script",
        "subject_id": "usr_demo",
        "payload": {
            "order_id": f"ord_{uuid.uuid4().hex[:8]}",
            "amount": 49.99,
            "currency": "USD",
            "recipient": {
                "email": "demo@example.com",
                "push_token": "tok_demo_push",
            },
        },
    }

    async with httpx2.AsyncClient(base_url=base_url, timeout=10.0) as client:
        r_health = await client.get("/health")
        _print_step("GET /health", r_health.status_code, r_health.json())

        r_ready = await client.get("/ready")
        _print_step("GET /ready", r_ready.status_code, r_ready.json())

        r_post = await client.post(
            "/events",
            json=event_payload,
            headers={"X-API-Key": producer_key},
        )
        _print_step("POST /events", r_post.status_code, r_post.json())

        await asyncio.sleep(1.5)

        r_evt = await client.get(
            f"/events/{event_id}",
            headers={"X-API-Key": producer_key},
        )
        evt_body = r_evt.json()
        _print_step(f"GET /events/{event_id}", r_evt.status_code, evt_body)

        notifications = evt_body.get("notifications", []) if isinstance(evt_body, dict) else []
        if notifications:
            first_id = notifications[0]["id"]
            r_ntf = await client.get(
                f"/notifications/{first_id}",
                headers={"X-API-Key": admin_key},
            )
            _print_step(f"GET /notifications/{first_id}", r_ntf.status_code, r_ntf.json())

        r_queues = await client.get("/admin/queues", headers={"X-API-Key": admin_key})
        _print_step("GET /admin/queues", r_queues.status_code, r_queues.json())

        r_providers = await client.get("/admin/providers", headers={"X-API-Key": admin_key})
        _print_step("GET /admin/providers", r_providers.status_code, r_providers.json())

        r_metrics = await client.get("/metrics")
        _print_step("GET /metrics (head)", r_metrics.status_code, r_metrics.text)

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_demo()))
