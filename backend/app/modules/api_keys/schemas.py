"""Pydantic schemas for API key management."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CreateApiKeyRequest(BaseModel):
    """Request payload for creating a new API key."""

    name: str = Field(min_length=1, max_length=100)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)

    @field_validator("name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("API key name must not be blank")
        return cleaned


class ApiKeyMetadataResponse(BaseModel):
    """API key metadata (never includes raw key or hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    key_prefix: str
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class CreateApiKeyResponse(ApiKeyMetadataResponse):
    """Creation response containing the raw key shown exactly once."""

    api_key: str
