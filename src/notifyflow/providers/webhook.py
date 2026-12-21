"""Outbound HTTP webhook provider with send-time SSRF guard & HMAC signing.

Traceability: T-24, FR-12, FR-16, NFR-6, ADR-007, ADR-008.
"""

from __future__ import annotations

import asyncio
import logging

import httpx2

from notifyflow.core.errors import AppError
from notifyflow.core.ssrf import DnsResolver, validate_webhook_url
from notifyflow.providers.base import DeliveryRequest, DeliveryResult
from notifyflow.reliability.retry import classify_delivery_outcome, parse_retry_after
from notifyflow.reliability.webhook_signing import sign_webhook_payload

logger = logging.getLogger(__name__)


class HttpWebhookProvider:
    """Async HTTP webhook dispatcher using ``httpx2`` with redirects disabled."""

    channel: str = "webhook"

    def __init__(
        self,
        *,
        app_env: str,
        allowed_private_hosts: frozenset[str] = frozenset(),
        name: str = "http_webhook",
        timeout_seconds: float = 10.0,
        max_retry_delay_seconds: float = 300.0,
        transport: httpx2.AsyncBaseTransport | None = None,
        dns_resolver: DnsResolver | None = None,
    ) -> None:
        self.name = name
        self._app_env = app_env
        self._allowed_private_hosts = allowed_private_hosts
        self._timeout_seconds = timeout_seconds
        self._max_retry_delay_seconds = max_retry_delay_seconds
        self._transport = transport
        self._dns_resolver = dns_resolver

    async def send(self, request: DeliveryRequest) -> DeliveryResult:
        """Re-check SSRF, sign body bytes, and POST with ``follow_redirects=False``."""
        try:
            target_url = await asyncio.to_thread(
                validate_webhook_url,
                request.recipient,
                app_env=self._app_env,
                allowed_private_hosts=self._allowed_private_hosts,
                resolver=self._dns_resolver,
            )
        except AppError as exc:
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=None,
                retryable=False,
                error_code="SSRF_BLOCKED",
                error_message=exc.message,
            )

        secret = str(request.metadata.get("signing_secret", ""))
        webhook_id = str(request.metadata.get("webhook_endpoint_id", ""))
        raw_body = request.body.encode("utf-8")
        timestamp_hdr, signature_hdr = sign_webhook_payload(secret, raw_body)

        headers = {
            "Content-Type": "application/json",
            "X-Event-ID": request.event_id,
            "X-Webhook-ID": webhook_id,
            "X-Notification-ID": request.notification_id,
            "X-Timestamp": timestamp_hdr,
            "X-Signature": signature_hdr,
            "Idempotency-Key": request.idempotency_key,
        }

        try:
            async with httpx2.AsyncClient(
                timeout=self._timeout_seconds,
                follow_redirects=False,
                transport=self._transport,
            ) as client:
                response = await client.post(target_url, content=raw_body, headers=headers)
        except httpx2.TimeoutException as exc:
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=None,
                retryable=True,
                error_code="TIMEOUT",
                error_message=str(exc) or "Webhook request timed out",
            )
        except httpx2.HTTPError as exc:
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=None,
                retryable=True,
                error_code="CONNECTION_ERROR",
                error_message=str(exc),
            )

        status_code = response.status_code
        classification = classify_delivery_outcome(response_code=status_code)
        if classification.kind == "success":
            return DeliveryResult(
                ok=True,
                provider=self.name,
                response_code=status_code,
                retryable=False,
            )

        retry_after = (
            parse_retry_after(
                response.headers.get("retry-after"),
                max_delay_seconds=self._max_retry_delay_seconds,
            )
            if status_code in (429, 503)
            else None
        )
        return DeliveryResult(
            ok=False,
            provider=self.name,
            response_code=status_code,
            retryable=(classification.kind == "retryable"),
            retry_after_seconds=retry_after,
            error_code=classification.reason.upper(),
            error_message=f"HTTP {status_code}",
        )
