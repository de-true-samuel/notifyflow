"""SSRF validation guard for outbound webhook URLs (T-22, FR-16, NFR-6, ADR-008).

Follows docs/RELIABILITY_AND_FAILURE_MODES.md §7.2. Run both on webhook registration
and immediately before outbound delivery to defend against DNS rebinding.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from notifyflow.core.errors import AppError

logger = logging.getLogger(__name__)

DnsResolver = Callable[[str], list[str]]


def _default_resolve(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    return list({str(entry[4][0]) for entry in infos if entry[4]})


def _is_forbidden_ip(ip_str: str) -> bool:
    addr = ipaddress.ip_address(ip_str)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _block(url: str, reason: str) -> AppError:
    logger.warning("SSRF guard blocked webhook URL url=%r reason=%s", url, reason)
    return AppError(
        status_code=422,
        code="SSRF_BLOCKED",
        message=f"Webhook URL blocked by SSRF protection: {reason}",
        details={"reason": reason},
    )


def validate_webhook_url(
    url: str,
    *,
    app_env: str,
    allowed_private_hosts: frozenset[str] = frozenset(),
    resolver: DnsResolver | None = None,
) -> str:
    """Validate an outbound webhook URL against SSRF rules or raise ``422 SSRF_BLOCKED``."""
    stripped = url.strip()
    parsed = urlsplit(stripped)
    scheme = parsed.scheme.lower()
    is_prod = app_env.lower() == "production"

    if scheme not in ("https", "http"):
        raise _block(stripped, f"unsupported scheme {scheme!r}")
    if is_prod and scheme != "https":
        raise _block(stripped, "only https:// URLs are permitted in production")
    if parsed.username is not None or parsed.password is not None:
        raise _block(stripped, "embedded credentials in URL are forbidden")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise _block(stripped, "missing hostname")

    if not is_prod and hostname in allowed_private_hosts:
        return stripped

    # Literal IP address check
    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_forbidden_ip(str(ip_literal)):
            raise _block(stripped, f"forbidden IP address {ip_literal}")
        return stripped

    # DNS resolution check (all returned IPv4/IPv6 addresses)
    resolve_fn = resolver if resolver is not None else _default_resolve
    try:
        resolved_ips = resolve_fn(hostname)
    except OSError as exc:
        raise _block(stripped, f"hostname resolution failed: {exc}") from exc

    if not resolved_ips:
        raise _block(stripped, "hostname resolved to no IP addresses")

    for ip_str in resolved_ips:
        try:
            forbidden = _is_forbidden_ip(ip_str)
        except ValueError as exc:
            raise _block(stripped, f"invalid resolved IP address {ip_str!r}") from exc
        if forbidden:
            raise _block(stripped, f"hostname resolves to forbidden IP {ip_str}")

    return stripped
