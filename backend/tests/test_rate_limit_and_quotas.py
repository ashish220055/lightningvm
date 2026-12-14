"""Tests for Redis rate limiting, ownership enforcement, and VM quota guardrails."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.dependencies import assert_resource_owner
from app.core.exceptions import AppError
from app.db.models.user import User
from app.db.models.vm import Vm, VmImage, VmProfile
from app.db.session import create_engine_and_sessionmaker
from app.main import create_app
from app.modules.usage.service import enforce_vm_creation_quota

pytestmark = pytest.mark.usefixtures("clean_state")


async def test_rate_limit_enforced_on_auth_endpoint(test_settings: Settings) -> None:
    """Exceeding auth_rate_limit_per_minute returns 429 RATE_LIMIT_EXCEEDED."""
    strict_settings = test_settings.model_copy(update={"auth_rate_limit_per_minute": 2})
    app = create_app(strict_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            r1 = await ac.post(
                "/api/v1/auth/login",
                json={"email": "rl1@example.com", "password": "Password123!"},
            )
            r2 = await ac.post(
                "/api/v1/auth/login",
                json={"email": "rl2@example.com", "password": "Password123!"},
            )
            r3 = await ac.post(
                "/api/v1/auth/login",
                json={"email": "rl3@example.com", "password": "Password123!"},
            )

    assert r1.status_code == 401
    assert r2.status_code == 401
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


async def test_redis_unavailable_returns_503_on_login(test_settings: Settings) -> None:
    """When Redis is unavailable, login fails safely with 503 and no secret leakage."""
    broken_redis = test_settings.model_copy(update={"redis_url": "redis://127.0.0.1:59997/0"})
    app = create_app(broken_redis)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            resp = await ac.post(
                "/api/v1/auth/login",
                json={"email": "test@example.com", "password": "Password123!"},
            )

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_assert_resource_owner_enforces_ownership() -> None:
    """Ownership helper blocks other users unless admin is explicitly permitted."""
    owner_id = uuid4()
    other_user = User(id=uuid4(), email="other@example.com", password_hash="x", role="user")
    admin_user = User(id=uuid4(), email="admin@example.com", password_hash="x", role="admin")
    owner_user = User(id=owner_id, email="owner@example.com", password_hash="x", role="user")

    assert_resource_owner(owner_id, owner_user)
    assert_resource_owner(owner_id, admin_user, allow_admin=True)

    with pytest.raises(AppError) as exc_other:
        assert_resource_owner(owner_id, other_user)
    assert exc_other.value.status_code == 403

    with pytest.raises(AppError) as exc_admin:
        assert_resource_owner(owner_id, admin_user, allow_admin=False)
    assert exc_admin.value.status_code == 403


async def test_quota_enforcement_for_concurrent_vms_and_ttl(test_settings: Settings) -> None:
    """Quota service enforces TTL bounds, suspended status, and concurrent active VMs."""
    quota_settings = test_settings.model_copy(
        update={
            "default_user_max_concurrent_vms": 2,
            "min_vm_ttl_seconds": 30,
            "max_vm_ttl_seconds": 600,
        }
    )

    engine, session_factory = create_engine_and_sessionmaker(quota_settings)
    try:
        async with session_factory() as db:
            user = User(
                email="quota@example.com",
                password_hash="hash",
                role="user",
                status="active",
            )
            profile = VmProfile(
                name="small-test",
                vcpu=1,
                memory_mb=256,
                disk_mb=512,
                max_runtime_seconds=600,
                max_execution_seconds=30,
            )
            image = VmImage(
                name="python-slim",
                version="v1",
                kernel_digest="sha256:k",
                rootfs_digest="sha256:r",
                architecture="x86_64",
            )
            db.add_all([user, profile, image])
            await db.flush()

            # TTL out of bounds
            with pytest.raises(AppError) as low_ttl:
                await enforce_vm_creation_quota(db, user, ttl_seconds=10, settings=quota_settings)
            assert low_ttl.value.code == "INVALID_VM_TTL"

            with pytest.raises(AppError) as high_ttl:
                await enforce_vm_creation_quota(db, user, ttl_seconds=9999, settings=quota_settings)
            assert high_ttl.value.code == "INVALID_VM_TTL"

            # Add 2 active VMs and 1 stopped VM
            now = datetime.now(UTC)
            db.add_all(
                [
                    Vm(
                        user_id=user.id,
                        profile_id=profile.id,
                        image_id=image.id,
                        status="ready",
                        idempotency_key="k1",
                        requested_at=now,
                        expires_at=now + timedelta(seconds=300),
                    ),
                    Vm(
                        user_id=user.id,
                        profile_id=profile.id,
                        image_id=image.id,
                        status="queued",
                        idempotency_key="k2",
                        requested_at=now,
                        expires_at=now + timedelta(seconds=300),
                    ),
                    Vm(
                        user_id=user.id,
                        profile_id=profile.id,
                        image_id=image.id,
                        status="stopped",
                        idempotency_key="k3",
                        requested_at=now,
                        expires_at=now + timedelta(seconds=300),
                    ),
                ]
            )
            await db.commit()

            with pytest.raises(AppError) as quota_exc:
                await enforce_vm_creation_quota(db, user, ttl_seconds=300, settings=quota_settings)
            assert quota_exc.value.status_code == 429
            assert quota_exc.value.code == "VM_QUOTA_EXCEEDED"

            # Suspended user rejected even before TTL/count
            user.status = "suspended"
            with pytest.raises(AppError) as susp_exc:
                await enforce_vm_creation_quota(db, user, ttl_seconds=300, settings=quota_settings)
            assert susp_exc.value.code == "ACCOUNT_SUSPENDED"
    finally:
        await engine.dispose()
