"""Tests for API key creation, hashing, expiration, revocation, and ownership."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.config import Settings
from app.db.models.audit import AuditLog
from app.db.models.user import ApiKey
from app.db.session import create_engine_and_sessionmaker

pytestmark = pytest.mark.usefixtures("clean_state")


async def _create_user_and_token(client: AsyncClient, email: str) -> str:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    assert login.status_code == 200
    return str(login.json()["access_token"])


async def test_api_key_shown_once_hashed_in_db_and_authenticates(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """API keys are returned once, stored only as peppered hashes, and authenticate requests."""
    token = await _create_user_and_token(client, "keyowner@example.com")

    create_resp = await client.post(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "ci-runner", "expires_in_days": 30},
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    raw_key = created["api_key"]
    assert raw_key.startswith("lvm_")
    assert created["key_prefix"] == raw_key[:12]

    # List endpoint returns metadata only (never raw key or key_hash)
    list_resp = await client.get(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_resp.status_code == 200
    items = list_resp.json()
    assert len(items) == 1
    assert "api_key" not in items[0]
    assert "key_hash" not in items[0]
    assert items[0]["key_prefix"] == raw_key[:12]

    # Authenticate with API key on /users/me
    me_resp = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "keyowner@example.com"

    # API key cannot be used on JWT-only logout endpoint
    logout_with_key = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {raw_key}"},
    )
    assert logout_with_key.status_code == 401

    # Verify DB and audit logs never contain raw key
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            db_key = await db.get(ApiKey, UUID(created["id"]))
            assert db_key is not None
            assert db_key.key_hash != raw_key
            assert raw_key not in db_key.key_hash
            assert db_key.last_used_at is not None

            audit_rows = (await db.scalars(select(AuditLog))).all()
            for row in audit_rows:
                assert raw_key not in str(row.details)
    finally:
        await engine.dispose()


async def test_revoked_and_expired_api_keys_are_rejected(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Revoked and expired API keys return 401."""
    token = await _create_user_and_token(client, "revoker@example.com")

    k1 = (
        await client.post(
            "/api/v1/api-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "to-revoke"},
        )
    ).json()
    k2 = (
        await client.post(
            "/api/v1/api-keys",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": "to-expire", "expires_in_days": 1},
        )
    ).json()

    # Revoke k1
    del_resp = await client.delete(
        f"/api/v1/api-keys/{k1['id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert del_resp.status_code == 204

    revoked_use = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {k1['api_key']}"},
    )
    assert revoked_use.status_code == 401
    assert revoked_use.json()["error"]["code"] == "API_KEY_REVOKED"

    # Force k2 expiration in DB
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            await db.execute(
                update(ApiKey)
                .where(ApiKey.id == UUID(k2["id"]))
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=5))
            )
            await db.commit()
    finally:
        await engine.dispose()

    expired_use = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {k2['api_key']}"},
    )
    assert expired_use.status_code == 401
    assert expired_use.json()["error"]["code"] == "API_KEY_EXPIRED"


async def test_cross_user_api_key_revocation_denied(client: AsyncClient) -> None:
    """User B cannot list or revoke User A's API key."""
    token_a = await _create_user_and_token(client, "usera@example.com")
    token_b = await _create_user_and_token(client, "userb@example.com")

    key_a = (
        await client.post(
            "/api/v1/api-keys",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"name": "user-a-key"},
        )
    ).json()

    list_b = await client.get(
        "/api/v1/api-keys",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert list_b.status_code == 200
    assert list_b.json() == []

    revoke_by_b = await client.delete(
        f"/api/v1/api-keys/{key_a['id']}",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert revoke_by_b.status_code == 403
    assert revoke_by_b.json()["error"]["code"] == "FORBIDDEN"

    # Key A remains usable for User A
    still_valid = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {key_a['api_key']}"},
    )
    assert still_valid.status_code == 200
