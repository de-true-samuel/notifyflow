# ADR-009: Immutable Versioned Templates & Sandboxed Jinja2

- **Date:** 2026-12-19
- **Status:** `Proposed (Default)` — *Owner must confirm `OQ-6` (seed-only in MVP vs CRUD)*

## Context
Templates decouple message wording from event ingestion. Editing a template in place must never break or mutate an in-flight retry of an older notification (`FR-7`). Rendering user-supplied event payloads also introduces Server-Side Template Injection (SSTI) and XSS risks if done carelessly.

## Options Considered

1. **PostgreSQL `templates` table with immutable `(name, version, channel)` rows + Jinja2 `SandboxedEnvironment` + `StrictUndefined` + `autoescape=True` (HTML)** *(Recommended Default)*
   - *Pros:* Pinned `template_id` on every notification guarantees historical/retry consistency; `SandboxedEnvironment` blocks `__class__`/`__mro__`/attribute traversal; `StrictUndefined` catches missing payload fields immediately as non-retryable `TEMPLATE_RENDER_ERROR`; Jinja2 supports standard `{{order_id}}` syntax from the scope doc (§24).
   - *Cons:* Slightly more setup than `str.format_map`.
   - *Wrong choice if:* Templates require complex multi-locale MJML compilation (out of scope for v1).
2. **Python `str.format_map`**
   - *Pros:* Zero extra dependency.
   - *Cons:* Weak conditionals/loops, awkward escaping, subtle format-string attribute access risks.
3. **Unsandboxed Jinja2 `Environment`**
   - *Pros:* One line shorter.
   - *Cons:* Arbitrary code execution risk if a template is ever user-authored.

## Decision
Use **immutable versioned templates** stored in PostgreSQL (`UNIQUE(name, version, channel)`), seeded idempotently for v1 (`OQ-6`), and rendered exclusively via Jinja2 `SandboxedEnvironment` with `StrictUndefined` and autoescaping for HTML email bodies. Missing template variables fail immediately without retries (`DEAD_LETTER`).

## Consequences
- `+` Safe against SSTI/XSS and silent blank renderings
- `+` Exact audit reproducibility for retried notifications
- `-` Changing a template requires inserting a new version row (`v2`) rather than overwriting `v1`
- **What would change this decision:** Adding a rich email design system or localization (`locale` column in `(name, version, channel, locale)`).
