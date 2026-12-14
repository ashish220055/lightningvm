"""Tests for registration, login, JWT refresh rotation, and logout revocation."""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.security import create_access_token
from app.db.models.audit import AuditLog
from app.db.models.user import User
from app.db.session import create_engine_and_sessionmaker

pytestmark = pytest.mark.usefixtures("clean_state")


async def _register_and_login(
    client: AsyncClient,
    email: str = "alice@example.com",
    password: str = "StrongPass123!",
) -> tuple[dict, dict]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
    )
    assert reg.status_code == 201
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    return reg.json(), login.json()


async def test_register_normalizes_email_and_hashes_password(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Registration normalizes email, stores Argon2id hash, and rejects duplicates."""
    resp = await client.post(
        "/api/v1/auth/register",
        json={"email": "  Alice.Example@Example.COM ", "password": "StrongPassword123!"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["email"] == "alice.example@example.com"
    assert data["role"] == "user"
    assert data["status"] == "active"
    assert "password_hash" not in data

    # Duplicate email (different casing) rejected with 409
    dup = await client.post(
        "/api/v1/auth/register",
        json={"email": "ALICE.EXAMPLE@example.com", "password": "AnotherPassword123!"},
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"

    # Verify stored password hash is Argon2id, not plaintext
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            user = await db.scalar(select(User).where(User.email == "alice.example@example.com"))
            assert user is not None
            assert user.password_hash.startswith("$argon2id$")
            assert "StrongPassword123!" not in user.password_hash
    finally:
        await engine.dispose()


async def test_login_valid_and_invalid_credentials(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Valid credentials issue tokens; invalid credentials return 401 and audit cleanly."""
    await client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.com", "password": "CorrectPassword123!"},
    )

    bad_pw = await client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "WrongPassword!"},
    )
    assert bad_pw.status_code == 401
    assert bad_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

    unknown = await client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "WrongPassword!"},
    )
    assert unknown.status_code == 401

    good = await client.post(
        "/api/v1/auth/login",
        json={"email": "BOB@example.com", "password": "CorrectPassword123!"},
    )
    assert good.status_code == 200
    tokens = good.json()
    assert tokens["token_type"] == "bearer"
    assert tokens["expires_in"] > 0

    me = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["email"] == "bob@example.com"
    assert "quotas" in me.json()

    # Audit log must never contain password material
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            logs = (await db.scalars(select(AuditLog))).all()
            actions = {entry.action for entry in logs}
            assert "auth.login_failed" in actions
            assert "auth.login_succeeded" in actions
            for entry in logs:
                assert "WrongPassword!" not in str(entry.details)
                assert "CorrectPassword123!" not in str(entry.details)
    finally:
        await engine.dispose()


async def test_refresh_rotates_tokens_and_rejects_replay(client: AsyncClient) -> None:
    """Refresh returns a new token pair and invalidates the previous refresh token."""
    _, tokens = await _register_and_login(client)

    refreshed = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refreshed.status_code == 200
    new_tokens = refreshed.json()
    assert new_tokens["refresh_token"] != tokens["refresh_token"]

    # Replaying the rotated refresh token fails
    replay = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "INVALID_TOKEN"

    # Access token rejected as refresh token
    wrong_type = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": new_tokens["access_token"]},
    )
    assert wrong_type.status_code == 401


async def test_logout_revokes_access_and_refresh_tokens(client: AsyncClient) -> None:
    """Logout blocklists the current access token and revokes the refresh session."""
    _, tokens = await _register_and_login(client)

    logout_resp = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert logout_resp.status_code == 204

    me_after = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert me_after.status_code == 401
    assert me_after.json()["error"]["code"] == "TOKEN_REVOKED"

    refresh_after = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    assert refresh_after.status_code == 401


async def test_suspended_user_and_expired_token_rejected(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Suspended users and expired JWTs cannot authenticate."""
    user_data, tokens = await _register_and_login(client, email="suspended@example.com")

    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            await db.execute(
                update(User).where(User.email == "suspended@example.com").values(status="suspended")
            )
            await db.commit()
    finally:
        await engine.dispose()

    login_blocked = await client.post(
        "/api/v1/auth/login",
        json={"email": "suspended@example.com", "password": "StrongPass123!"},
    )
    assert login_blocked.status_code == 403
    assert login_blocked.json()["error"]["code"] == "ACCOUNT_SUSPENDED"

    me_blocked = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert me_blocked.status_code == 401

    # Expired token test
    expired_settings = test_settings.model_copy(update={"jwt_access_token_expire_minutes": -1})
    expired_token, _, _ = create_access_token(
        user_data["id"],
        "user",
        expired_settings,
    )
    assert timedelta(minutes=-1).total_seconds() < 0
    expired_resp = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401
    assert expired_resp.json()["error"]["code"] == "TOKEN_EXPIRED"
