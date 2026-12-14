"""Users API router."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_current_user,
    get_db,
    rate_limit,
)
from app.db.models.user import User
from app.modules.usage.service import get_quota_summary
from app.modules.users.schemas import UserProfileResponse

router = APIRouter(prefix="/users", tags=["users"])


@router.get(
    "/me",
    response_model=UserProfileResponse,
    dependencies=[Depends(rate_limit("api_users_me", lambda s: s.api_rate_limit_per_minute))],
)
async def read_current_user(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> UserProfileResponse:
    """Return the authenticated user's profile and active resource quotas."""
    quotas = await get_quota_summary(db, current_user.id, settings)
    return UserProfileResponse(
        id=current_user.id,
        email=current_user.email,
        role=current_user.role,
        status=current_user.status,
        created_at=current_user.created_at,
        quotas=quotas,
    )
