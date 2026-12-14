"""Service functions for listing and resolving approved VM images."""

from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.db.models.vm import VmImage
from app.modules.vm_images.schemas import VmImageResponse


async def list_enabled_images(db: AsyncSession) -> list[VmImageResponse]:
    """Return all enabled VM images ordered by name and version."""
    stmt = (
        select(VmImage)
        .where(VmImage.enabled.is_(True))
        .order_by(VmImage.name.asc(), VmImage.version.desc())
    )
    rows = (await db.scalars(stmt)).all()
    return [VmImageResponse.model_validate(row) for row in rows]


async def resolve_enabled_image(db: AsyncSession, identifier: str) -> VmImage:
    """Resolve an enabled VM image by UUID, 'name:version', or 'name'."""
    cleaned = identifier.strip()
    image: VmImage | None = None

    try:
        image_uuid = UUID(cleaned)
    except ValueError:
        image_uuid = None

    if image_uuid is not None:
        image = await db.get(VmImage, image_uuid)
    elif ":" in cleaned:
        name_part, version_part = cleaned.split(":", 1)
        image = await db.scalar(
            select(VmImage).where(
                VmImage.name == name_part,
                VmImage.version == version_part,
            )
        )
    else:
        image = await db.scalar(
            select(VmImage)
            .where(VmImage.name == cleaned, VmImage.enabled.is_(True))
            .order_by(VmImage.created_at.desc())
            .limit(1)
        )

    if image is None or not image.enabled:
        raise AppError(
            code="VM_IMAGE_NOT_FOUND",
            message="The requested VM image is unavailable",
            status_code=status.HTTP_404_NOT_FOUND,
        )
    return image
