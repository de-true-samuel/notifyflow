"""Declarative YAML notification rules engine (T-9, FR-5).

Supports exact payload equality matching (including simple dotted paths).
No dynamic code execution or expression DSL is permitted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from notifyflow.schemas.events import EVENT_TYPE_RE

Channel = Literal["email", "webhook", "sms", "push"]
Category = Literal["transactional", "marketing", "security", "reminder"]
ConditionValue = str | int | float | bool


class RuleConfigError(ValueError):
    """Raised when notification rule configuration fails startup validation."""


class NotificationRule(BaseModel):
    """Single validated rule mapping an ``event_type`` to a notification target."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    event_type: str
    channel: Channel
    category: Category
    template_name: str | None = None
    template_version: int | None = Field(default=None, ge=1)
    conditions: dict[str, ConditionValue] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Rule id must not be blank.")
        return stripped

    @field_validator("event_type")
    @classmethod
    def validate_event_type(cls, value: str) -> str:
        if not EVENT_TYPE_RE.match(value):
            raise ValueError("event_type must match ^[a-z][a-z0-9_]*(\\.[a-z0-9_]+)+$.")
        return value

    @field_validator("conditions")
    @classmethod
    def validate_conditions(
        cls,
        value: dict[str, ConditionValue],
    ) -> dict[str, ConditionValue]:
        for path in value:
            if not path or any(not part for part in path.split(".")):
                raise ValueError(f"Invalid condition path {path!r}.")
        return value

    @model_validator(mode="after")
    def validate_template_requirement(self) -> NotificationRule:
        if self.channel != "webhook":
            if self.template_name is None or not self.template_name.strip():
                raise ValueError(f"template_name is required for channel {self.channel!r}.")
        elif self.template_name is not None and not self.template_name.strip():
            raise ValueError("template_name must not be blank when provided.")
        return self


def _resolve_dotted_path(payload: Mapping[str, Any], path: str) -> tuple[bool, Any]:
    current: Any = payload
    for segment in path.split("."):
        if not isinstance(current, Mapping) or segment not in current:
            return False, None
        current = current[segment]
    return True, current


def _matches_conditions(
    conditions: Mapping[str, ConditionValue],
    payload: Mapping[str, Any],
) -> bool:
    for path, expected in conditions.items():
        found, actual = _resolve_dotted_path(payload, path)
        if not found:
            return False
        if type(actual) is not type(expected) or actual != expected:
            return False
    return True


class RuleEngine:
    """In-memory matcher over strictly validated notification rules."""

    def __init__(self, rules: Sequence[NotificationRule]) -> None:
        seen_ids: set[str] = set()
        by_event_type: dict[str, list[NotificationRule]] = {}
        for rule in rules:
            if rule.id in seen_ids:
                raise RuleConfigError(f"Duplicate rule id: {rule.id!r}")
            seen_ids.add(rule.id)
            by_event_type.setdefault(rule.event_type, []).append(rule)

        self._rules = tuple(rules)
        self._by_event_type = {k: tuple(v) for k, v in by_event_type.items()}

    @property
    def rules(self) -> tuple[NotificationRule, ...]:
        """Return all loaded rules in declaration order."""
        return self._rules

    @classmethod
    def from_yaml(cls, path: str | Path) -> RuleEngine:
        """Load and validate rules from a YAML file on disk."""
        file_path = Path(path)
        if not file_path.is_file():
            raise RuleConfigError(f"Rules config file not found: {file_path}")
        try:
            content = file_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuleConfigError(f"Unable to read rules config file {file_path}: {exc}") from exc
        return cls.from_yaml_string(content)

    @classmethod
    def from_yaml_string(cls, yaml_text: str) -> RuleEngine:
        """Parse and strictly validate rules from a YAML string."""
        try:
            raw = yaml.safe_load(yaml_text)
        except yaml.YAMLError as exc:
            raise RuleConfigError(f"Invalid YAML in rules config: {exc}") from exc

        if not isinstance(raw, Mapping) or "rules" not in raw:
            raise RuleConfigError("Rules config must be a mapping with a top-level 'rules' list.")

        raw_rules = raw["rules"]
        if not isinstance(raw_rules, list):
            raise RuleConfigError("Top-level 'rules' field must be a list.")

        parsed: list[NotificationRule] = []
        for idx, item in enumerate(raw_rules):
            try:
                parsed.append(NotificationRule.model_validate(item))
            except ValidationError as exc:
                raise RuleConfigError(f"Invalid rule at index {idx}: {exc}") from exc

        return cls(parsed)

    def match(self, event_type: str, payload: Mapping[str, Any]) -> list[NotificationRule]:
        """Return all rules matching ``event_type`` and exact payload conditions."""
        candidates = self._by_event_type.get(event_type, ())
        return [rule for rule in candidates if _matches_conditions(rule.conditions, payload)]
