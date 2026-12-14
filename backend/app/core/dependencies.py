"""FastAPI dependency injection for DB, Redis, auth principals, ownership, and rate limits."""

import ipaddress
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.security import API_KEY_RAW_PREFIX, TokenPayload, decode_token, hash_api_key
from app.db.models.user import ApiKey, User

logger = logging.getLogger(__name__)

_bearer_scheme = HTTPBearer(auto_error=False)


def access_blocklist_key(jti: str) -> str:
    """Return Redis key used for revoked JWT access token JTIs."""
    return f"lightningvm:revoked_access:{jti}"


def refresh_session_key(jti: str) -> str:
    """Return Redis key used for active refresh token sessions."""
    return f"lightningvm:refresh_session:{jti}"


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    """Authenticated user context along with credential metadata."""

    user: User
    auth_method: Literal["jwt", "api_key"]
    token_jti: str | None = None
    token_exp: int | None = None
    api_key_id: UUID | None = None


def get_app_settings(request: Request) -> Settings:
    """Return active application settings."""
    return getattr(request.app.state, "settings", None) or get_settings()


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """Yield a request-scoped async SQLAlchemy session."""
    session_factory = request.app.state.db_session_factory
    async with session_factory() as session:
        yield session


def get_redis(request: Request) -> Redis:
    """Return the shared async Redis client."""
    return request.app.state.redis


def get_client_ip(request: Request) -> str | None:
    """Extract and validate client IP address for rate limiting and audit logging."""
    candidate: str | None = None
    forwarded_for = request.headers.get("X-Forwarded-For")
    if forwarded_for:
        candidate = forwarded_for.split(",")[0].strip()
    elif request.client:
        candidate = request.client.host

    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


async def _authenticate_jwt(
    raw_token: str,
    db: AsyncSession,
    redis: Redis,
    settings: Settings,
) -> AuthenticatedPrincipal:
    payload: TokenPayload = decode_token(raw_token, expected_type="access", settings=settings)

    try:
        is_revoked = await redis.exists(access_blocklist_key(payload.jti))
    except Exception as exc:
        logger.warning("redis_revocation_check_failed", extra={"error_type": type(exc).__name__})
        raise AppError(
            code="SERVICE_UNAVAILABLE",
            message="Authentication session store is temporarily unavailable",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    if is_revoked:
        raise AppError(
            code="TOKEN_REVOKED",
            message="Authentication token has been revoked",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    user = await db.get(User, payload.sub)
    if user is None or user.status != "active":
        raise AppError(
            code="UNAUTHORIZED",
            message="Account is unavailable or inactive",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    return AuthenticatedPrincipal(
        user=user,
        auth_method="jwt",
        token_jti=payload.jti,
        token_exp=payload.exp,
    )


async def _authenticate_api_key(
    raw_key: str,
    db: AsyncSession,
    settings: Settings,
) -> AuthenticatedPrincipal:
    key_hash = hash_api_key(raw_key, settings.api_key_pepper.get_secret_value())
    stmt = (
        select(ApiKey, User)
        .join(User, ApiKey.user_id == User.id)
        .where(ApiKey.key_hash == key_hash)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise AppError(
            code="INVALID_API_KEY",
            message="Invalid API key",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    api_key, user = row
    now = datetime.now(UTC)

    if api_key.revoked_at is not None:
        raise AppError(
            code="API_KEY_REVOKED",
            message="API key has been revoked",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if api_key.expires_at is not None and api_key.expires_at <= now:
        raise AppError(
            code="API_KEY_EXPIRED",
            message="API key has expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    if user.status != "active":
        raise AppError(
            code="UNAUTHORIZED",
            message="Account is unavailable or inactive",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    api_key.last_used_at = now
    await db.commit()

    return AuthenticatedPrincipal(
        user=user,
        auth_method="api_key",
        api_key_id=api_key.id,
    )


async def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> AuthenticatedPrincipal:
    """Authenticate a caller via Bearer JWT access token or Bearer API key."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            code="UNAUTHORIZED",
            message="Authentication credentials were not provided",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    raw_credential = credentials.credentials.strip()
    if raw_credential.startswith(API_KEY_RAW_PREFIX):
        return await _authenticate_api_key(raw_credential, db=db, settings=settings)

    return await _authenticate_jwt(raw_credential, db=db, redis=redis, settings=settings)


async def get_current_jwt_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> AuthenticatedPrincipal:
    """Authenticate a browser/session caller using a JWT access token only."""
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            code="UNAUTHORIZED",
            message="Authentication credentials were not provided",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    raw_credential = credentials.credentials.strip()
    if raw_credential.startswith(API_KEY_RAW_PREFIX):
        raise AppError(
            code="INVALID_TOKEN",
            message="This endpoint requires a JWT access token",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    return await _authenticate_jwt(raw_credential, db=db, redis=redis, settings=settings)


async def get_current_user(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> User:
    """Return the authenticated User ORM model (JWT or API key)."""
    return principal.user


def assert_resource_owner(
    resource_user_id: UUID,
    current_user: User,
    *,
    allow_admin: bool = True,
) -> None:
    """Enforce resource ownership unless an admin is explicitly permitted."""
    if current_user.id == resource_user_id:
        return
    if allow_admin and current_user.role == "admin":
        return
    raise AppError(
        code="FORBIDDEN",
        message="You do not have permission to access this resource",
        status_code=status.HTTP_403_FORBIDDEN,
    )


def rate_limit(
    scope: str,
    limit_getter: Callable[[Settings], int],
    window_seconds: int = 60,
) -> Callable[..., object]:
    """Create a Redis-backed fixed-window rate-limiting dependency."""

    async def _enforce_rate_limit(
        request: Request,
        redis: Redis = Depends(get_redis),
        settings: Settings = Depends(get_app_settings),
    ) -> None:
        limit = limit_getter(settings)
        client_ip = get_client_ip(request) or "unknown"
        key = f"lightningvm:ratelimit:{scope}:{client_ip}"
        try:
            count = await redis.incr(key)
            if count == 1:
                await redis.expire(key, window_seconds)
        except Exception as exc:
            logger.warning("rate_limit_redis_failed", extra={"error_type": type(exc).__name__})
            raise AppError(
                code="SERVICE_UNAVAILABLE",
                message="Rate-limiting service is temporarily unavailable",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            ) from exc

        if count > limit:
            raise AppError(
                code="RATE_LIMIT_EXCEEDED",
                message="Too many requests. Please try again later.",
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

    return _enforce_rate_limit
