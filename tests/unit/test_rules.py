"""Unit tests for the declarative YAML notification rules engine (T-9, FR-5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from notifyflow.notifications.rules import RuleConfigError, RuleEngine

DEFAULT_RULES_PATH = Path("config/rules/default.yaml")


@pytest.mark.unit
def test_default_rules_match_order_created_and_payments() -> None:
    engine = RuleEngine.from_yaml(DEFAULT_RULES_PATH)

    order_rules = engine.match("order.created", {"order_id": "ord_1"})
    assert [(r.channel, r.template_name, r.category) for r in order_rules] == [
        ("email", "order_confirmation", "transactional"),
        ("push", "order_created", "transactional"),
    ]

    failed_rules = engine.match("payment.failed", {"payment_id": "pay_1"})
    assert [(r.channel, r.template_name, r.category) for r in failed_rules] == [
        ("email", "payment_failed", "transactional"),
        ("sms", "payment_failed", "transactional"),
    ]

    paid_rules = engine.match("payment.completed", {"payment_id": "pay_2"})
    assert [(r.channel, r.template_name, r.category) for r in paid_rules] == [
        ("email", "payment_completed", "transactional"),
        ("sms", "payment_completed", "transactional"),
        ("webhook", None, "transactional"),
    ]

    reminder_rules = engine.match("reminder.scheduled", {"message": "Due tomorrow"})
    assert [(r.channel, r.template_name, r.category) for r in reminder_rules] == [
        ("email", "reminder", "reminder"),
    ]


@pytest.mark.unit
def test_unknown_event_type_returns_empty_list() -> None:
    engine = RuleEngine.from_yaml(DEFAULT_RULES_PATH)
    assert engine.match("user.avatar.updated", {}) == []


@pytest.mark.unit
def test_conditions_match_exact_and_nested_dotted_paths_without_type_coercion() -> None:
    yaml_text = """
rules:
  - id: r_ngn_vip_email
    event_type: order.created
    channel: email
    category: transactional
    template_name: order_confirmation
    conditions:
      currency: NGN
      customer.vip: true
"""
    engine = RuleEngine.from_yaml_string(yaml_text)

    assert len(engine.match("order.created", {"currency": "NGN", "customer": {"vip": True}})) == 1
    assert engine.match("order.created", {"currency": "USD", "customer": {"vip": True}}) == []
    assert engine.match("order.created", {"currency": "NGN", "customer": {"vip": False}}) == []
    # Exact match must not coerce 1 == True
    assert engine.match("order.created", {"currency": "NGN", "customer": {"vip": 1}}) == []
    assert engine.match("order.created", {"currency": "NGN"}) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("yaml_text", "match_msg"),
    [
        ("rules: [unclosed", "Invalid YAML"),
        ("not_rules: []", "rules"),
        (
            """
rules:
  - id: r_bad_channel
    event_type: order.created
    channel: telegram
    category: transactional
    template_name: order_confirmation
""",
            "channel",
        ),
        (
            """
rules:
  - id: r_missing_tpl
    event_type: order.created
    channel: email
    category: transactional
""",
            "template_name",
        ),
        (
            """
rules:
  - id: r_dup
    event_type: order.created
    channel: email
    category: transactional
    template_name: order_confirmation
  - id: r_dup
    event_type: order.created
    channel: push
    category: transactional
    template_name: order_created
""",
            "Duplicate rule id",
        ),
        (
            """
rules:
  - id: r_bad_category
    event_type: order.created
    channel: email
    category: newsletter
    template_name: order_confirmation
""",
            "category",
        ),
    ],
)
def test_invalid_rules_yaml_raises_rule_config_error(yaml_text: str, match_msg: str) -> None:
    with pytest.raises(RuleConfigError, match=match_msg):
        RuleEngine.from_yaml_string(yaml_text)


@pytest.mark.unit
def test_missing_rules_file_raises_rule_config_error(tmp_path: Path) -> None:
    with pytest.raises(RuleConfigError, match="not found"):
        RuleEngine.from_yaml(tmp_path / "missing.yaml")
