"""API router for approved VM images."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db, rate_limit
from app.db.models.user import User
from app.modules.vm_images.schemas import VmImageResponse
from app.modules.vm_images.service import list_enabled_images

router = APIRouter(prefix="/vm-images", tags=["vm-images"])


@router.get(
    "",
    response_model=list[VmImageResponse],
    dependencies=[Depends(rate_limit("api_vm_images", lambda s: s.api_rate_limit_per_minute))],
)
async def get_vm_images(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[VmImageResponse]:
    """List enabled immutable guest images."""
    return await list_enabled_images(db)
