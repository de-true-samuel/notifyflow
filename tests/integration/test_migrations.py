"""Integration tests for ORM models and Alembic migration 001 (T-3).

Traceability: FR-1, FR-4, FR-7, FR-9, FR-16, FR-18, T-3.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from notifyflow.core.clock import utc_now
from notifyflow.core.config import get_settings
from notifyflow.db.session import create_engine

REPO_ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TABLES = {
    "api_keys",
    "delivery_attempts",
    "events",
    "notifications",
    "outbox_events",
    "templates",
    "user_preferences",
    "webhook_endpoints",
}


def _run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.integration
def test_alembic_upgrade_downgrade_reupgrade_succeeds() -> None:
    up1 = _run_alembic("upgrade", "head")
    assert up1.returncode == 0, f"upgrade head failed:\n{up1.stdout}\n{up1.stderr}"

    down = _run_alembic("downgrade", "base")
    assert down.returncode == 0, f"downgrade base failed:\n{down.stdout}\n{down.stderr}"

    up2 = _run_alembic("upgrade", "head")
    assert up2.returncode == 0, f"re-upgrade head failed:\n{up2.stdout}\n{up2.stderr}"


@pytest.mark.integration
async def test_schema_has_expected_tables_constraints_and_partial_indexes() -> None:
    up = _run_alembic("upgrade", "head")
    assert up.returncode == 0, f"upgrade head failed:\n{up.stdout}\n{up.stderr}"

    # Importing here verifies ORM models module exists and matches expected tables.
    from notifyflow.db import models  # noqa: F401
    from notifyflow.db.base import Base

    assert EXPECTED_TABLES.issubset(set(Base.metadata.tables.keys()))

    engine = create_engine(get_settings())
    try:
        async with engine.connect() as conn:
            tables_res = await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
                )
            )
            actual_tables = {row[0] for row in tables_res.fetchall()}
            assert actual_tables == EXPECTED_TABLES

            indexes_res = await conn.execute(
                text("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public'")
            )
            index_defs = {row[0]: row[1] for row in indexes_res.fetchall()}

            assert any(
                "outbox_events" in d and "published_at IS NULL" in d for d in index_defs.values()
            ), f"Missing partial index on outbox_events: {index_defs}"
            assert any(
                "notifications" in d and "scheduled_at" in d and "PENDING" in d
                for d in index_defs.values()
            ), f"Missing partial index on notifications.scheduled_at: {index_defs}"
            assert any(
                "notifications" in d and "next_retry_at" in d and "RETRYING" in d
                for d in index_defs.values()
            ), f"Missing partial index on notifications.next_retry_at: {index_defs}"
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_unique_and_check_constraints_enforced_by_postgres() -> None:
    up = _run_alembic("upgrade", "head")
    assert up.returncode == 0, f"upgrade head failed:\n{up.stdout}\n{up.stderr}"

    now = utc_now()
    engine = create_engine(get_settings())
    try:
        # 1. Duplicate events.id rejected
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO events (id, event_type, source, subject_id, payload, "
                    "payload_hash, occurred_at, status, created_at) "
                    "VALUES (:id, 'order.created', 'svc', 'usr_1', '{}'::jsonb, "
                    ":h, :now, 'RECEIVED', :now)"
                ),
                {"id": "evt_t3_dup", "h": "a" * 64, "now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO events (id, event_type, source, subject_id, payload, "
                            "payload_hash, occurred_at, status, created_at) "
                            "VALUES (:id, 'order.created', 'svc', 'usr_1', '{}'::jsonb, "
                            ":h, :now, 'RECEIVED', :now)"
                        ),
                        {"id": "evt_t3_dup", "h": "a" * 64, "now": now},
                    )
            await conn.rollback()

        # 2. Webhook notification without webhook_endpoint_id rejected
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO events (id, event_type, source, subject_id, payload, "
                    "payload_hash, occurred_at, status, created_at) "
                    "VALUES ('evt_t3_whk', 'order.created', 'svc', 'usr_1', '{}'::jsonb, "
                    ":h, :now, 'RECEIVED', :now)"
                ),
                {"h": "b" * 64, "now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO notifications (id, event_id, user_id, channel, category, "
                            "recipient, idempotency_key, status, attempt_count, max_attempts, "
                            "created_at, updated_at) "
                            "VALUES ('ntf_t3_bad', 'evt_t3_whk', 'usr_1', 'webhook', "
                            "'transactional', 'https://example.com', 'key_bad', 'QUEUED', "
                            "0, 5, :now, :now)"
                        ),
                        {"now": now},
                    )
            await conn.rollback()

        # 3. Duplicate notifications.idempotency_key and delivery_attempts(ntf_id, attempt_number)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO events (id, event_type, source, subject_id, payload, "
                    "payload_hash, occurred_at, status, created_at) "
                    "VALUES ('evt_t3_ntf', 'order.created', 'svc', 'usr_1', '{}'::jsonb, "
                    ":h, :now, 'RECEIVED', :now)"
                ),
                {"h": "c" * 64, "now": now},
            )
            await conn.execute(
                text(
                    "INSERT INTO notifications (id, event_id, user_id, channel, category, "
                    "recipient, idempotency_key, status, attempt_count, max_attempts, "
                    "created_at, updated_at) "
                    "VALUES ('ntf_t3_1', 'evt_t3_ntf', 'usr_1', 'email', 'transactional', "
                    "'u@example.com', 'idem_t3_1', 'QUEUED', 0, 5, :now, :now)"
                ),
                {"now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO notifications (id, event_id, user_id, channel, category, "
                            "recipient, idempotency_key, status, attempt_count, max_attempts, "
                            "created_at, updated_at) "
                            "VALUES ('ntf_t3_2', 'evt_t3_ntf', 'usr_1', 'email', 'transactional', "
                            "'u@example.com', 'idem_t3_1', 'QUEUED', 0, 5, :now, :now)"
                        ),
                        {"now": now},
                    )

            await conn.execute(
                text(
                    "INSERT INTO delivery_attempts (id, notification_id, attempt_number, "
                    "provider, idempotency_key, status, started_at) "
                    "VALUES ('att_t3_1', 'ntf_t3_1', 1, 'smtp', 'ntf_t3_1', 'FAILED', :now)"
                ),
                {"now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO delivery_attempts (id, notification_id, attempt_number, "
                            "provider, idempotency_key, status, started_at) "
                            "VALUES ('att_t3_2', 'ntf_t3_1', 1, 'smtp', 'ntf_t3_1', 'FAILED', :now)"
                        ),
                        {"now": now},
                    )
            await conn.rollback()

        # 4. Duplicate templates(name, version, channel) and api_keys.key_hash
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO templates (id, name, version, channel, subject, body, "
                    "is_active, created_at) "
                    "VALUES ('tpl_t3_1', 'order_created', 1, 'email', 'Hi', 'Body', true, :now)"
                ),
                {"now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO templates (id, name, version, channel, subject, body, "
                            "is_active, created_at) "
                            "VALUES ('tpl_t3_2', 'order_created', 1, 'email', 'Hi', 'Body', "
                            "true, :now)"
                        ),
                        {"now": now},
                    )

            await conn.execute(
                text(
                    "INSERT INTO api_keys (id, name, key_prefix, key_hash, scopes, "
                    "active, created_at) "
                    "VALUES ('key_t3_1', 'prod', 'nf_live_abc', :kh, '[\"producer\"]'::jsonb, "
                    "true, :now)"
                ),
                {"kh": "d" * 64, "now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO api_keys (id, name, key_prefix, key_hash, scopes, "
                            "active, created_at) "
                            "VALUES ('key_t3_2', 'dup', 'nf_live_xyz', :kh, '[\"admin\"]'::jsonb, "
                            "true, :now)"
                        ),
                        {"kh": "d" * 64, "now": now},
                    )
            await conn.rollback()

        # 5. Invalid channel and status rejected by CHECK constraints
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO events (id, event_type, source, subject_id, payload, "
                    "payload_hash, occurred_at, status, created_at) "
                    "VALUES ('evt_t3_chk', 'order.created', 'svc', 'usr_1', '{}'::jsonb, "
                    ":h, :now, 'RECEIVED', :now)"
                ),
                {"h": "e" * 64, "now": now},
            )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO notifications (id, event_id, user_id, channel, category, "
                            "recipient, idempotency_key, status, attempt_count, max_attempts, "
                            "created_at, updated_at) "
                            "VALUES ('ntf_t3_ch', 'evt_t3_chk', 'usr_1', 'carrier_pigeon', "
                            "'transactional', 'u@example.com', 'idem_ch', 'QUEUED', 0, 5, "
                            ":now, :now)"
                        ),
                        {"now": now},
                    )
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO notifications (id, event_id, user_id, channel, category, "
                            "recipient, idempotency_key, status, attempt_count, max_attempts, "
                            "created_at, updated_at) "
                            "VALUES ('ntf_t3_st', 'evt_t3_chk', 'usr_1', 'email', "
                            "'transactional', 'u@example.com', 'idem_st', 'BOGUS', 0, 5, "
                            ":now, :now)"
                        ),
                        {"now": now},
                    )
            await conn.rollback()
    finally:
        await engine.dispose()
