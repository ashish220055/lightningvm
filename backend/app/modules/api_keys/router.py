"""API key management router."""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    get_app_settings,
    get_client_ip,
    get_current_user,
    get_db,
    rate_limit,
)
from app.db.models.user import User
from app.modules.api_keys.schemas import (
    ApiKeyMetadataResponse,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
)
from app.modules.api_keys.service import (
    create_user_api_key,
    list_user_api_keys,
    revoke_user_api_key,
)

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


@router.get(
    "",
    response_model=list[ApiKeyMetadataResponse],
    dependencies=[Depends(rate_limit("api_keys_list", lambda s: s.api_rate_limit_per_minute))],
)
async def list_api_keys(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ApiKeyMetadataResponse]:
    """List metadata for the authenticated user's API keys."""
    return await list_user_api_keys(db, user_id=current_user.id)


@router.post(
    "",
    response_model=CreateApiKeyResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("api_keys_create", lambda s: s.api_rate_limit_per_minute))],
)
async def create_api_key(
    payload: CreateApiKeyRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> CreateApiKeyResponse:
    """Create a new API key and return the raw secret once."""
    return await create_user_api_key(
        db,
        settings,
        user=current_user,
        name=payload.name,
        expires_in_days=payload.expires_in_days,
        source_ip=get_client_ip(request),
    )


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit("api_keys_revoke", lambda s: s.api_rate_limit_per_minute))],
)
async def revoke_api_key(
    key_id: UUID,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Revoke one of the authenticated user's API keys."""
    await revoke_user_api_key(
        db,
        key_id=key_id,
        current_user=current_user,
        source_ip=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
