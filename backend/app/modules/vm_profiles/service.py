"""Service functions for listing and resolving approved VM profiles."""

from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.db.models.vm import VmProfile
from app.modules.vm_profiles.schemas import VmProfileResponse


async def list_enabled_profiles(db: AsyncSession) -> list[VmProfileResponse]:
    """Return all enabled VM profiles ordered by vCPU and memory."""
    stmt = (
        select(VmProfile)
        .where(VmProfile.enabled.is_(True))
        .order_by(VmProfile.vcpu.asc(), VmProfile.memory_mb.asc(), VmProfile.name.asc())
    )
    rows = (await db.scalars(stmt)).all()
    return [VmProfileResponse.model_validate(row) for row in rows]


async def resolve_enabled_profile(db: AsyncSession, identifier: str) -> VmProfile:
    """Resolve an enabled VM profile by name or UUID string."""
    cleaned = identifier.strip()
    profile: VmProfile | None = None

    try:
        profile_uuid = UUID(cleaned)
    except ValueError:
        profile_uuid = None

    if profile_uuid is not None:
        profile = await db.get(VmProfile, profile_uuid)
    else:
        profile = await db.scalar(select(VmProfile).where(VmProfile.name == cleaned))

    if profile is None or not profile.enabled:
        raise AppError(
            code="VM_PROFILE_NOT_FOUND",
            message="The requested VM profile is unavailable",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return profile
