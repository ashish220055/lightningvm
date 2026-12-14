"""Authentication business logic (registration, login, refresh, logout)."""

import logging
import time

from fastapi import status
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import (
    AuthenticatedPrincipal,
    access_blocklist_key,
    refresh_session_key,
)
from app.core.exceptions import AppError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)
from app.db.models.user import User
from app.modules.audit.service import record_audit_event
from app.modules.auth.schemas import RegisteredUserResponse, TokenResponse

logger = logging.getLogger(__name__)


async def register_user(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    source_ip: str | None,
) -> RegisteredUserResponse:
    """Register a new user account with normalized lowercase email and Argon2id hash."""
    normalized_email = email.strip().lower()

    existing = await db.scalar(select(User).where(func.lower(User.email) == normalized_email))
    if existing is not None:
        raise AppError(
            code="EMAIL_ALREADY_EXISTS",
            message="An account with this email already exists",
            status_code=status.HTTP_409_CONFLICT,
        )

    user = User(
        email=normalized_email,
        password_hash=hash_password(password),
        role="user",
        status="active",
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="EMAIL_ALREADY_EXISTS",
            message="An account with this email already exists",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc

    await record_audit_event(
        db,
        action="user.registered",
        resource_type="user",
        user_id=user.id,
        resource_id=user.id,
        details={"email": normalized_email},
        source_ip=source_ip,
    )
    await db.commit()
    await db.refresh(user)
    return RegisteredUserResponse.model_validate(user)


async def _issue_token_pair(
    user: User,
    redis: Redis,
    settings: Settings,
) -> TokenResponse:
    access_token, _, expires_in = create_access_token(user.id, user.role, settings)
    refresh_token, refresh_jti, refresh_ttl = create_refresh_token(user.id, user.role, settings)

    try:
        await redis.set(refresh_session_key(refresh_jti), str(user.id), ex=refresh_ttl)
    except Exception as exc:
        logger.warning("redis_session_store_failed", extra={"error_type": type(exc).__name__})
        raise AppError(
            code="SERVICE_UNAVAILABLE",
            message="Authentication session store is temporarily unavailable",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


async def login_user(
    db: AsyncSession,
    redis: Redis,
    settings: Settings,
    *,
    email: str,
    password: str,
    source_ip: str | None,
) -> TokenResponse:
    """Authenticate email/password and return short-lived JWT access + refresh tokens."""
    normalized_email = email.strip().lower()
    user = await db.scalar(select(User).where(func.lower(User.email) == normalized_email))

    if user is None or not verify_password(password, user.password_hash):
        await record_audit_event(
            db,
            action="auth.login_failed",
            resource_type="user",
            user_id=user.id if user else None,
            resource_id=user.id if user else None,
            details={"email": normalized_email},
            source_ip=source_ip,
            commit=True,
        )
        raise AppError(
            code="INVALID_CREDENTIALS",
            message="Invalid email or password",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if user.status != "active":
        await record_audit_event(
            db,
            action="auth.login_blocked",
            resource_type="user",
            user_id=user.id,
            resource_id=user.id,
            details={"reason": "account_suspended"},
            source_ip=source_ip,
            commit=True,
        )
        raise AppError(
            code="ACCOUNT_SUSPENDED",
            message="Account is suspended",
            status_code=status.HTTP_403_FORBIDDEN,
        )

    tokens = await _issue_token_pair(user, redis=redis, settings=settings)
    await record_audit_event(
        db,
        action="auth.login_succeeded",
        resource_type="user",
        user_id=user.id,
        resource_id=user.id,
        source_ip=source_ip,
        commit=True,
    )
    return tokens


async def refresh_session(
    db: AsyncSession,
    redis: Redis,
    settings: Settings,
    *,
    refresh_token: str,
) -> TokenResponse:
    """Validate and rotate a refresh token session."""
    payload = decode_token(refresh_token, expected_type="refresh", settings=settings)

    try:
        stored_user_id = await redis.getdel(refresh_session_key(payload.jti))
    except Exception as exc:
        logger.warning("redis_session_read_failed", extra={"error_type": type(exc).__name__})
        raise AppError(
            code="SERVICE_UNAVAILABLE",
            message="Authentication session store is temporarily unavailable",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    if not stored_user_id or stored_user_id != str(payload.sub):
        raise AppError(
            code="INVALID_TOKEN",
            message="Refresh session is invalid or expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    user = await db.get(User, payload.sub)
    if user is None or user.status != "active":
        raise AppError(
            code="UNAUTHORIZED",
            message="Account is unavailable or inactive",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    return await _issue_token_pair(user, redis=redis, settings=settings)


async def logout_session(
    db: AsyncSession,
    redis: Redis,
    settings: Settings,
    *,
    principal: AuthenticatedPrincipal,
    refresh_token: str | None,
    source_ip: str | None,
) -> None:
    """Revoke the current access token JTI and optional refresh token session."""
    try:
        if principal.token_jti and principal.token_exp:
            remaining_ttl = max(1, principal.token_exp - int(time.time()))
            await redis.set(access_blocklist_key(principal.token_jti), "1", ex=remaining_ttl)

        if refresh_token:
            payload = decode_token(refresh_token, expected_type="refresh", settings=settings)
            if payload.sub == principal.user.id:
                await redis.delete(refresh_session_key(payload.jti))
    except AppError:
        raise
    except Exception as exc:
        logger.warning("redis_logout_failed", extra={"error_type": type(exc).__name__})
        raise AppError(
            code="SERVICE_UNAVAILABLE",
            message="Authentication session store is temporarily unavailable",
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        ) from exc

    await record_audit_event(
        db,
        action="auth.logout",
        resource_type="user",
        user_id=principal.user.id,
        resource_id=principal.user.id,
        source_ip=source_ip,
        commit=True,
    )
