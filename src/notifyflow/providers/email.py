"""Email providers: MockEmailProvider (T-15) and SmtpEmailProvider (T-16, FR-12)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from email.message import EmailMessage

import aiosmtplib

from notifyflow.providers.base import (
    DeliveryRequest,
    DeliveryResult,
    MockChannelProvider,
    MockFaultMode,
)

logger = logging.getLogger(__name__)


class MockEmailProvider(MockChannelProvider):
    """Fault-injectable mock email provider for unit, load, and failover tests."""

    def __init__(
        self,
        *,
        name: str = "mock_email",
        default_mode: MockFaultMode = "success",
        scripted_modes: Sequence[MockFaultMode] | None = None,
        retry_after_seconds: float = 30.0,
    ) -> None:
        super().__init__(
            name=name,
            channel="email",
            default_mode=default_mode,
            scripted_modes=scripted_modes,
            retry_after_seconds=retry_after_seconds,
        )


class SmtpEmailProvider:
    """Async SMTP email adapter (tested end-to-end against Mailpit)."""

    channel: str = "email"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        from_address: str,
        name: str = "smtp",
        username: str | None = None,
        password: str | None = None,
        use_tls: bool = False,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.name = name
        self._host = host
        self._port = port
        self._from_address = from_address
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._timeout_seconds = timeout_seconds

    def _build_message(self, request: DeliveryRequest) -> EmailMessage:
        msg = EmailMessage()
        msg["From"] = self._from_address
        msg["To"] = request.recipient
        msg["Subject"] = request.subject or ""
        msg["X-Notification-ID"] = request.notification_id
        msg["X-Event-ID"] = request.event_id
        msg["Idempotency-Key"] = request.idempotency_key
        msg.set_content(request.body)
        msg.add_alternative(request.body, subtype="html")
        return msg

    async def send(self, request: DeliveryRequest) -> DeliveryResult:
        """Send an email via SMTP and normalize errors into ``DeliveryResult``."""
        message = self._build_message(request)
        try:
            _errors, response_text = await aiosmtplib.send(
                message,
                hostname=self._host,
                port=self._port,
                username=self._username,
                password=self._password,
                start_tls=self._use_tls,
                timeout=self._timeout_seconds,
            )
            return DeliveryResult(
                ok=True,
                provider=self.name,
                response_code=250,
                retryable=False,
                external_id=(response_text or "").strip() or None,
            )
        except aiosmtplib.SMTPResponseException as exc:
            retryable = 400 <= exc.code < 500
            logger.warning(
                "SMTP response error ntf=%s code=%d retryable=%s: %s",
                request.notification_id,
                exc.code,
                retryable,
                exc.message,
            )
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=exc.code,
                retryable=retryable,
                error_code=f"SMTP_{exc.code}",
                error_message=exc.message,
            )
        except (aiosmtplib.SMTPException, TimeoutError, OSError) as exc:
            logger.warning(
                "SMTP transport error ntf=%s host=%s:%d: %s",
                request.notification_id,
                self._host,
                self._port,
                exc,
            )
            return DeliveryResult(
                ok=False,
                provider=self.name,
                response_code=None,
                retryable=True,
                error_code="SMTP_CONNECTION_ERROR",
                error_message=str(exc),
            )
