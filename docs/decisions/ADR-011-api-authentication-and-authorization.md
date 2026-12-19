# ADR-011: API Authentication & Authorization

- **Date:** 2026-12-19
- **Status:** `Proposed (Default)` — *Owner must confirm `OQ-8` (single-tenant vs multi-tenant)*

## Context
NotifyFlow is a backend service-to-service notification infrastructure platform, not an end-user web app. Producer services, preference clients, and platform operators need authenticated access with clear privilege separation (`FR-18`), while `GET /health`, `GET /ready`, and internal `GET /metrics` remain accessible for probes/scraping.

## Options Considered

1. **Hashed API keys in PostgreSQL (`api_keys`) with RBAC scopes (`producer`, `preferences`, `admin`)** *(Recommended Default)*
   - *Pros:* Simple, revocable immediately, zero external identity-provider setup, standard for internal/developer platform APIs, easy to rotate and audit by `key_prefix`.
   - *Cons:* Not suited for interactive end-user login/SSO (explicitly out of scope).
   - *Wrong choice if:* End users log in directly from browsers (use OAuth/OIDC/JWT sessions instead).
2. **Stateless JWT bearer tokens**
   - *Pros:* Avoids DB lookup per request.
   - *Cons:* Harder to revoke instantly without a blocklist; requires key management and an issuer service (unnecessary overhead for v1).
3. **No authentication**
   - *Pros:* Fastest demo.
   - *Cons:* Violates scope §36 (`API authentication`, `authorization`).

## Decision
Use **API keys** (`nf_live_<32+ random chars>`) passed via `X-API-Key` or `Authorization: Bearer <key>`. Store only `SHA-256` hashes in `api_keys.key_hash` (plus visible `key_prefix` for debugging) and compare with `hmac.compare_digest`. Enforce scoped authorization dependencies (`producer`, `preferences`, `admin`). Single-tenant scope assumed pending `OQ-8`.

## Consequences
- `+` Raw API keys never live in PostgreSQL or logs
- `+` Instant key revocation and expiration (`expires_at`)
- `+` Clean least-privilege separation between producers and admins
- `-` One indexed PK/unique lookup per API call (negligible; can cache briefly in-process with short TTL later if load testing demands it)
- **What would change this decision:** Introducing multi-tenant customer accounts (add `tenant_id` column to `api_keys`, `events`, `notifications`, `webhook_endpoints`, `templates`).
