"""Dashboard summary API router."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, get_db, rate_limit
from app.db.models.user import User
from app.modules.usage.schemas import DashboardSummaryResponse
from app.modules.usage.service import get_dashboard_summary

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get(
    "/summary",
    response_model=DashboardSummaryResponse,
    dependencies=[
        Depends(rate_limit("api_dashboard_summary", lambda s: s.api_rate_limit_per_minute))
    ],
)
async def dashboard_summary(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DashboardSummaryResponse:
    """Return user-visible aggregate VM, execution, and provisioning latency summary."""
    return await get_dashboard_summary(
        db,
        user_id=current_user.id,
        runtime=request.app.state.vm_runtime,
    )
