"""API router for approved VM profiles."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db, rate_limit
from app.db.models.user import User
from app.modules.vm_profiles.schemas import VmProfileResponse
from app.modules.vm_profiles.service import list_enabled_profiles

router = APIRouter(prefix="/vm-profiles", tags=["vm-profiles"])


@router.get(
    "",
    response_model=list[VmProfileResponse],
    dependencies=[Depends(rate_limit("api_vm_profiles", lambda s: s.api_rate_limit_per_minute))],
)
async def get_vm_profiles(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[VmProfileResponse]:
    """List enabled server-managed VM profiles."""
    return await list_enabled_profiles(db)
