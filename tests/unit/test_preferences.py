"""Unit tests for user notification preference policy evaluation (T-10, FR-6)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from notifyflow.notifications.preferences import (
    default_enabled_for,
    is_notification_allowed,
)
from notifyflow.schemas.preferences import PreferenceItem


@pytest.mark.unit
@pytest.mark.parametrize(
    ("policy", "category", "expected"),
    [
        ("allow_transactional", "security", True),
        ("allow_transactional", "transactional", True),
        ("allow_transactional", "reminder", True),
        ("allow_transactional", "marketing", False),
        ("allow_all", "marketing", True),
        ("deny_all", "transactional", False),
        ("deny_all", "marketing", False),
        ("deny_all", "security", True),
    ],
)
def test_default_enabled_for_policy_matrix(policy: str, category: str, expected: bool) -> None:
    assert default_enabled_for(category, policy) is expected  # type: ignore[arg-type]


@pytest.mark.unit
def test_is_notification_allowed_respects_explicit_and_mandatory_security() -> None:
    # Security can never be suppressed even if stored false
    assert is_notification_allowed("email", "security", False, "deny_all") is True
    assert is_notification_allowed("sms", "security", None, "deny_all") is True

    # Explicit preferences override default policy for non-security categories
    assert is_notification_allowed("sms", "transactional", False, "allow_transactional") is False
    assert is_notification_allowed("email", "marketing", True, "allow_transactional") is True
    assert is_notification_allowed("email", "marketing", None, "allow_transactional") is False
    assert is_notification_allowed("push", "reminder", False, "allow_all") is False


@pytest.mark.unit
def test_preference_item_rejects_invalid_channel_category_and_security_opt_out() -> None:
    with pytest.raises(ValidationError):
        PreferenceItem(channel="pigeon", category="transactional", enabled=True)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        PreferenceItem(channel="email", category="newsletter", enabled=True)  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="security"):
        PreferenceItem(channel="email", category="security", enabled=False)

    # Security enabled=True is allowed
    item = PreferenceItem(channel="email", category="security", enabled=True)
    assert item.enabled is True
