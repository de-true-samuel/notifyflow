"""Canonical event payload hashing and notification idempotency keys (FR-2, FR-5)."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def compute_event_payload_hash(
    *,
    event_type: str,
    source: str,
    subject_id: str,
    payload: dict[str, Any],
) -> str:
    """Return canonical SHA-256 hex digest of an event's semantic contents.

    Follows docs/ARCHITECTURE.md §4.4: invariant to key ordering and whitespace.
    """
    canonical = json.dumps(
        {
            "event_type": event_type,
            "source": source,
            "subject_id": subject_id,
            "payload": payload,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_notification_idempotency_key(
    event_id: str,
    rule_id: str,
    channel: str,
    destination_key: str,
) -> str:
    """Build deterministic unique key preventing duplicate fan-out notifications."""
    return f"{event_id}:{rule_id}:{channel}:{destination_key}"
