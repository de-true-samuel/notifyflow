"""Timezone-aware UTC clock and validation helpers (NFR-5)."""

from __future__ import annotations

from datetime import UTC, datetime


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(UTC)


def ensure_utc(value: datetime | str) -> datetime:
    """Parse/validate a timestamp and normalize it to UTC.

    Raises ValueError if the input is invalid or timezone-naive.
    """
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError("Timestamp must not be blank.")
        try:
            dt = datetime.fromisoformat(stripped)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO-8601 timestamp: {value!r}") from exc
    else:
        dt = value

    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware (naive datetimes are rejected).")

    return dt.astimezone(UTC)


def format_utc_iso(value: datetime) -> str:
    """Serialize a timezone-aware datetime as ISO-8601 UTC ending with 'Z'."""
    return ensure_utc(value).isoformat().replace("+00:00", "Z")
