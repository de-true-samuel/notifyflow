"""Unit tests for the sandboxed Jinja2 template renderer (T-11, FR-7, NFR-6)."""

from __future__ import annotations

import pytest

from notifyflow.templates.renderer import (
    TemplateRenderError,
    render_notification_template,
    render_template_text,
)


@pytest.mark.unit
def test_render_valid_email_template_and_escape_html() -> None:
    subject, body = render_notification_template(
        subject="Order {{ order_id }} confirmed",
        body="<p>Hello {{ name }}, your order {{ order_id }} is confirmed.</p>",
        context={"order_id": "ord_123", "name": "<script>alert(1)</script>"},
        channel="email",
    )

    assert subject == "Order ord_123 confirmed"
    assert "<script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "ord_123" in body


@pytest.mark.unit
def test_sms_and_subject_do_not_html_escape_plain_text() -> None:
    subject, body = render_notification_template(
        subject="Order {{ item }} & receipt",
        body="Paid {{ item }} & confirmed",
        context={"item": "A&B"},
        channel="sms",
    )
    assert subject == "Order A&B & receipt"
    assert body == "Paid A&B & confirmed"


@pytest.mark.unit
def test_missing_variable_raises_non_retryable_template_render_error() -> None:
    with pytest.raises(TemplateRenderError) as exc_info:
        render_template_text("Order {{ order_id }}", {}, autoescape_html=False)

    assert exc_info.value.code == "TEMPLATE_RENDER_ERROR"
    assert exc_info.value.retryable is False


@pytest.mark.unit
@pytest.mark.parametrize(
    "malicious_template",
    [
        '{{ "".__class__.__mro__ }}',
        "{{ ().__class__.__base__.__subclasses__() }}",
    ],
)
def test_ssti_payloads_are_blocked(malicious_template: str) -> None:
    with pytest.raises(TemplateRenderError) as exc_info:
        render_template_text(malicious_template, {}, autoescape_html=True)

    assert exc_info.value.code == "TEMPLATE_RENDER_ERROR"
    assert exc_info.value.retryable is False


@pytest.mark.unit
def test_invalid_jinja_syntax_raises_template_render_error() -> None:
    with pytest.raises(TemplateRenderError) as exc_info:
        render_template_text("{% if true %}unclosed", {}, autoescape_html=False)

    assert exc_info.value.code == "TEMPLATE_RENDER_ERROR"
