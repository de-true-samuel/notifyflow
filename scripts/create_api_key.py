"""CLI helper to create a hashed API key record in PostgreSQL (T-4, FR-18).

Usage:
    uv run python scripts/create_api_key.py --name local-producer --scopes producer
    uv run python scripts/create_api_key.py --name dev-admin --scopes admin \\
        --key-env ADMIN_API_KEY_BOOTSTRAP
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import timedelta

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.core.security import create_api_key_record
from notifyflow.db.session import create_engine, create_session_factory


async def _main(args: argparse.Namespace) -> None:
    raw_key: str | None = None
    if args.key_env:
        raw_key = os.environ.get(args.key_env)
        if not raw_key:
            raise SystemExit(f"Environment variable {args.key_env!r} is not set or empty.")

    expires_at = utc_now() + timedelta(days=args.expires_days) if args.expires_days else None
    scopes = [s.strip() for s in args.scopes.split(",") if s.strip()]

    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    try:
        key_meta, generated_raw = await create_api_key_record(
            factory,
            name=args.name,
            scopes=scopes,
            raw_key=raw_key,
            expires_at=expires_at,
        )
    finally:
        await engine.dispose()

    print(f"Created API key id={key_meta.id} name={key_meta.name!r} prefix={key_meta.key_prefix}")
    print(f"Scopes: {', '.join(key_meta.scopes)}")
    if generated_raw is not None:
        print(f"API_KEY (shown ONCE — store securely): {generated_raw}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create a hashed NotifyFlow API key.")
    parser.add_argument("--name", required=True, help="Human-readable label for the key.")
    parser.add_argument(
        "--scopes",
        required=True,
        help="Comma-separated scopes (producer, preferences, admin).",
    )
    parser.add_argument(
        "--expires-days",
        type=int,
        default=None,
        help="Optional expiry duration in days from now.",
    )
    parser.add_argument(
        "--key-env",
        default=None,
        help="Optional env var name containing a pre-generated key (never echoed).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    asyncio.run(_main(parse_args()))
