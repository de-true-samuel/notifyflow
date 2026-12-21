"""Prefixed monotonic ULID generator using only the Python standard library.

Generates lexicographically time-sortable 26-character Crockford Base32 ULIDs
with 3-letter domain prefixes per docs/ARCHITECTURE.md §4.1.
"""

from __future__ import annotations

import secrets
import threading
import time

_CROCKFORD_BASE32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_TIMESTAMP_MAX = (1 << 48) - 1
_RANDOM_MAX = (1 << 80) - 1

ID_PREFIXES: frozenset[str] = frozenset({"evt", "ntf", "att", "whk", "tpl", "key", "out", "req"})

_lock = threading.Lock()
_last_ts_ms = -1
_last_rand = 0


def _encode_base32(value: int, length: int) -> str:
    chars = ["0"] * length
    for idx in range(length - 1, -1, -1):
        chars[idx] = _CROCKFORD_BASE32[value & 0x1F]
        value >>= 5
    return "".join(chars)


def generate_ulid(*, timestamp_ms: int | None = None) -> str:
    """Generate a 26-character Crockford Base32 ULID.

    When ``timestamp_ms`` is omitted, generation is thread-safe and strictly
    monotonic within the same millisecond.
    """
    if timestamp_ms is not None:
        if not 0 <= timestamp_ms <= _TIMESTAMP_MAX:
            raise ValueError(f"timestamp_ms out of 48-bit unsigned range: {timestamp_ms}")
        rand_bits = int.from_bytes(secrets.token_bytes(10), byteorder="big")
        return f"{_encode_base32(timestamp_ms, 10)}{_encode_base32(rand_bits, 16)}"

    global _last_ts_ms, _last_rand
    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ts_ms:
            _last_ts_ms = now_ms
            _last_rand = int.from_bytes(secrets.token_bytes(10), byteorder="big")
        else:
            if _last_rand >= _RANDOM_MAX:
                _last_ts_ms += 1
                _last_rand = int.from_bytes(secrets.token_bytes(10), byteorder="big")
            else:
                _last_rand += 1
        ts_ms = _last_ts_ms
        rand_bits = _last_rand

    return f"{_encode_base32(ts_ms, 10)}{_encode_base32(rand_bits, 16)}"


def generate_id(prefix: str) -> str:
    """Generate a prefixed ULID string such as ``evt_01J...``."""
    if prefix not in ID_PREFIXES:
        supported = ", ".join(sorted(ID_PREFIXES))
        raise ValueError(f"Unsupported ID prefix {prefix!r}. Expected one of: {supported}")
    return f"{prefix}_{generate_ulid()}"
