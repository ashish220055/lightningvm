"""Pydantic schemas for user endpoints."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.modules.usage.schemas import QuotaSummaryResponse


class UserProfileResponse(BaseModel):
    """Current authenticated user profile and quota summary."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    role: str
    status: str
    created_at: datetime
    quotas: QuotaSummaryResponse
