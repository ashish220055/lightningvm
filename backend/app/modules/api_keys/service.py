"""API key lifecycle service."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import assert_resource_owner
from app.core.exceptions import AppError
from app.core.security import generate_api_key
from app.db.models.user import ApiKey, User
from app.modules.api_keys.schemas import ApiKeyMetadataResponse, CreateApiKeyResponse
from app.modules.audit.service import record_audit_event


async def list_user_api_keys(
    db: AsyncSession,
    *,
    user_id: UUID,
) -> list[ApiKeyMetadataResponse]:
    """List metadata for all API keys owned by the caller."""
    stmt = select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at.desc())
    keys = (await db.scalars(stmt)).all()
    return [ApiKeyMetadataResponse.model_validate(item) for item in keys]


async def create_user_api_key(
    db: AsyncSession,
    settings: Settings,
    *,
    user: User,
    name: str,
    expires_in_days: int | None,
    source_ip: str | None,
) -> CreateApiKeyResponse:
    """Create a hashed API key and return the raw key once."""
    raw_key, key_prefix, key_hash = generate_api_key(settings.api_key_pepper.get_secret_value())
    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days is not None else None
    )

    api_key = ApiKey(
        user_id=user.id,
        name=name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        expires_at=expires_at,
    )
    db.add(api_key)
    await db.flush()

    await record_audit_event(
        db,
        action="api_key.created",
        resource_type="api_key",
        user_id=user.id,
        resource_id=api_key.id,
        details={"key_prefix": key_prefix, "name": name},
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(api_key)

    metadata = ApiKeyMetadataResponse.model_validate(api_key)
    return CreateApiKeyResponse(**metadata.model_dump(), api_key=raw_key)


async def revoke_user_api_key(
    db: AsyncSession,
    *,
    key_id: UUID,
    current_user: User,
    source_ip: str | None,
) -> None:
    """Revoke an API key after verifying caller ownership."""
    api_key = await db.get(ApiKey, key_id)
    if api_key is None:
        raise AppError(
            code="API_KEY_NOT_FOUND",
            message="API key not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )

    try:
        assert_resource_owner(api_key.user_id, current_user, allow_admin=False)
    except AppError:
        await record_audit_event(
            db,
            action="api_key.revoke_denied",
            resource_type="api_key",
            user_id=current_user.id,
            resource_id=api_key.id,
            source_ip=source_ip,
            commit=True,
        )
        raise

    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
        await record_audit_event(
            db,
            action="api_key.revoked",
            resource_type="api_key",
            user_id=current_user.id,
            resource_id=api_key.id,
            details={"key_prefix": api_key.key_prefix},
            source_ip=source_ip,
        )
        await db.commit()
