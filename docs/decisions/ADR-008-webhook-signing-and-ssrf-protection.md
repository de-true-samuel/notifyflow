# ADR-008: Webhook Signing, Secret Encryption & SSRF Defense

- **Date:** 2026-12-19
- **Status:** `Accepted` (2026-12-21)

## Context
Outbound webhooks make NotifyFlow send HTTP `POST` requests to user-supplied URLs. That introduces two serious risks:
1. **Forged or replayed webhooks** received by merchants.
2. **SSRF (Server-Side Request Forgery)** — an attacker registering `http://169.254.169.254/latest/meta-data/` or `http://127.0.0.1:6379/` to probe internal infrastructure or cloud metadata.
Additionally, signing secrets must never be stored in plaintext or exposed in API responses.

## Options Considered

1. **`HMAC-SHA256` (`v1=<hex>`) over `"{timestamp}.{raw_body}"` + `Fernet` encryption at rest + strict DNS/IP SSRF filter (registration AND send time)** *(Recommended Default)*
   - *Pros:* Industry-standard pattern (same family as Stripe/GitHub/Svix); constant-time verification; timestamp enables replay window rejection (recommended 300s); `Fernet` (AES-128-CBC + HMAC) is built into `cryptography`; checking resolved IP at send time defends against DNS rebinding.
   - *Cons:* Requires managing `WEBHOOK_SECRET_ENCRYPTION_KEY` env var; local testing needs explicit `WEBHOOK_ALLOWED_PRIVATE_HOSTS` (disabled when `APP_ENV=production`).
   - *Wrong choice if:* Key rotation needs KMS/HSM envelope encryption immediately (can swap encryption wrapper later).
2. **Unsigned webhooks or plaintext secret storage**
   - *Pros:* Less code.
   - *Cons:* Directly violates scope §20, §36, and `NFR-6`. Unacceptable security posture.

## Decision
- Sign every outbound webhook with `X-Signature: v1=<hex(HMAC-SHA256(secret, "{X-Timestamp}.{raw_body}"))>`, `X-Timestamp`, `X-Event-ID`, `X-Webhook-ID`, `X-Notification-ID`, and `Idempotency-Key`.
- Encrypt `webhook_endpoints.secret_ciphertext` with `Fernet`; return raw secret **only once** on `POST /webhooks`.
- Validate SSRF rules both at registration time and immediately before sending (blocking loopback, RFC1918, link-local, metadata, multicast, reserved IPs; disallowing redirects; requiring `https://` in production).

## Consequences
- `+` Strong, demonstrable webhook security suitable for a portfolio backend
- `+` Safe local Docker testing via explicit dev-only allow-list (`WEBHOOK_ALLOWED_PRIVATE_HOSTS`)
- `-` Losing `WEBHOOK_SECRET_ENCRYPTION_KEY` prevents decrypting existing webhook secrets (document backup requirement)
- **What would change this decision:** Adding KMS envelope encryption or dual-secret rotation (v1.2 Could goal).
