"""Authentication API router."""

from fastapi import APIRouter, Depends, Request, Response, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    AuthenticatedPrincipal,
    get_app_settings,
    get_client_ip,
    get_current_jwt_principal,
    get_db,
    get_redis,
    rate_limit,
)
from app.modules.auth.schemas import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisteredUserResponse,
    RegisterRequest,
    TokenResponse,
)
from app.modules.auth.service import (
    login_user,
    logout_session,
    refresh_session,
    register_user,
)

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    response_model=RegisteredUserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit("auth_register", lambda s: s.auth_rate_limit_per_minute))],
)
async def register(
    payload: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> RegisteredUserResponse:
    """Register a new user account."""
    return await register_user(
        db,
        email=payload.email,
        password=payload.password,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit("auth_login", lambda s: s.auth_rate_limit_per_minute))],
)
async def login(
    payload: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    """Authenticate with email and password and issue JWT tokens."""
    return await login_user(
        db,
        redis,
        settings,
        email=payload.email,
        password=payload.password,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(rate_limit("auth_refresh", lambda s: s.auth_rate_limit_per_minute))],
)
async def refresh(
    payload: RefreshRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    """Rotate a refresh token and issue a fresh token pair."""
    return await refresh_session(
        db,
        redis,
        settings,
        refresh_token=payload.refresh_token,
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def logout(
    request: Request,
    payload: LogoutRequest | None = None,
    principal: AuthenticatedPrincipal = Depends(get_current_jwt_principal),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> Response:
    """Revoke the active JWT session."""
    await logout_session(
        db,
        redis,
        settings,
        principal=principal,
        refresh_token=payload.refresh_token if payload else None,
        source_ip=get_client_ip(request),
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
