"""Tests for approved VM profiles and images listing and validation."""

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.db.models.vm import VmImage, VmProfile
from app.db.session import create_engine_and_sessionmaker

pytestmark = pytest.mark.usefixtures("clean_state")


async def _get_token(client: AsyncClient, email: str = "catalog@example.com") -> str:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "StrongPassword123!"},
    )
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongPassword123!"},
    )
    return str(resp.json()["access_token"])


async def test_profiles_and_images_require_auth(client: AsyncClient) -> None:
    """Profile and image catalog endpoints require authentication."""
    p_resp = await client.get("/api/v1/vm-profiles")
    i_resp = await client.get("/api/v1/vm-images")
    assert p_resp.status_code == 401
    assert i_resp.status_code == 401


async def test_list_enabled_profiles_and_images_excludes_disabled(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Seeded profiles/images are returned; disabled entries are excluded and rejected."""
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            db.add(
                VmProfile(
                    name="disabled-gpu",
                    vcpu=4,
                    memory_mb=2048,
                    disk_mb=4096,
                    max_runtime_seconds=600,
                    max_execution_seconds=30,
                    enabled=False,
                )
            )
            db.add(
                VmImage(
                    name="disabled-img",
                    version="0.1",
                    kernel_digest="sha256:aa",
                    rootfs_digest="sha256:bb",
                    architecture="x86_64",
                    enabled=False,
                )
            )
            await db.commit()
    finally:
        await engine.dispose()

    token = await _get_token(client)
    headers = {"Authorization": f"Bearer {token}"}

    profiles_resp = await client.get("/api/v1/vm-profiles", headers=headers)
    assert profiles_resp.status_code == 200
    profile_names = [p["name"] for p in profiles_resp.json()]
    assert "small" in profile_names
    assert "medium" in profile_names
    assert "disabled-gpu" not in profile_names

    images_resp = await client.get("/api/v1/vm-images", headers=headers)
    assert images_resp.status_code == 200
    image_names = [i["name"] for i in images_resp.json()]
    assert "python-slim-v1" in image_names
    assert "disabled-img" not in image_names

    # Reject unknown or disabled profile/image on VM create
    bad_profile = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "bad-profile-1"},
        json={"profile": "disabled-gpu", "image": "python-slim-v1", "ttl_seconds": 300},
    )
    assert bad_profile.status_code == 404
    assert bad_profile.json()["error"]["code"] == "VM_PROFILE_NOT_FOUND"

    bad_image = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "bad-image-1"},
        json={"profile": "small", "image": "disabled-img", "ttl_seconds": 300},
    )
    assert bad_image.status_code == 404
    assert bad_image.json()["error"]["code"] == "VM_IMAGE_NOT_FOUND"
