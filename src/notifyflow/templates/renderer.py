"""Safe sandboxed Jinja2 template rendering (T-11, FR-7, NFR-6, ADR-009)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment

_HTML_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=True)
_TEXT_ENV = SandboxedEnvironment(undefined=StrictUndefined, autoescape=False)


class TemplateRenderError(Exception):
    """Non-retryable template compilation or rendering failure."""

    code: str = "TEMPLATE_RENDER_ERROR"
    retryable: bool = False

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def render_template_text(
    source: str,
    context: Mapping[str, Any],
    *,
    autoescape_html: bool,
) -> str:
    """Render a Jinja2 template safely using ``SandboxedEnvironment`` + ``StrictUndefined``."""
    env = _HTML_ENV if autoescape_html else _TEXT_ENV
    try:
        template = env.from_string(source)
        return template.render(**context)
    except TemplateError as exc:
        raise TemplateRenderError(f"Template rendering failed: {exc}") from exc


def render_notification_template(
    *,
    subject: str | None,
    body: str,
    context: Mapping[str, Any],
    channel: str,
) -> tuple[str | None, str]:
    """Render subject (plain text) and body (HTML autoescaped for ``email``)."""
    rendered_subject = (
        render_template_text(subject, context, autoescape_html=False)
        if subject is not None
        else None
    )
    rendered_body = render_template_text(body, context, autoescape_html=(channel == "email"))
    return rendered_subject, rendered_body
