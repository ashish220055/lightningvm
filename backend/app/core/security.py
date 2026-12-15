"""Cryptographic utilities for passwords (Argon2id), JWTs, and API keys."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import status
from jwt import ExpiredSignatureError, InvalidTokenError

from app.core.config import Settings
from app.core.exceptions import AppError

API_KEY_RAW_PREFIX = "lvm_"
_password_hasher = PasswordHasher()


@dataclass(frozen=True, slots=True)
class TokenPayload:
    """Decoded and validated JWT claims."""

    sub: UUID
    role: str
    token_type: Literal["access", "refresh"]
    jti: str
    exp: int
    iat: int


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    try:
        return bool(_password_hasher.verify(password_hash, plain_password))
    except (VerifyMismatchError, InvalidHashError):
        return False


def _create_jwt_token(
    *,
    user_id: UUID,
    role: str,
    token_type: Literal["access", "refresh"],
    expires_delta: timedelta,
    settings: Settings,
) -> tuple[str, str, int]:
    now = datetime.now(UTC)
    jti = str(uuid4())
    exp_dt = now + expires_delta
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": token_type,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(exp_dt.timestamp()),
    }
    encoded = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return encoded, jti, int(expires_delta.total_seconds())


def create_access_token(
    user_id: UUID,
    role: str,
    settings: Settings,
) -> tuple[str, str, int]:
    """Create a short-lived JWT access token."""
    return _create_jwt_token(
        user_id=user_id,
        role=role,
        token_type="access",
        expires_delta=timedelta(minutes=settings.jwt_access_token_expire_minutes),
        settings=settings,
    )


def create_refresh_token(
    user_id: UUID,
    role: str,
    settings: Settings,
) -> tuple[str, str, int]:
    """Create a JWT refresh token."""
    return _create_jwt_token(
        user_id=user_id,
        role=role,
        token_type="refresh",
        expires_delta=timedelta(days=settings.jwt_refresh_token_expire_days),
        settings=settings,
    )


def decode_token(
    token: str,
    expected_type: Literal["access", "refresh"],
    settings: Settings,
) -> TokenPayload:
    """Decode and validate a JWT token's signature, expiration, and type."""
    try:
        raw_payload = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "role", "type", "jti", "exp", "iat"]},
        )
    except ExpiredSignatureError as exc:
        raise AppError(
            code="TOKEN_EXPIRED",
            message="Authentication token has expired",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc
    except InvalidTokenError as exc:
        raise AppError(
            code="INVALID_TOKEN",
            message="Invalid authentication token",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    if raw_payload.get("type") != expected_type:
        raise AppError(
            code="INVALID_TOKEN",
            message="Invalid authentication token type",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    try:
        sub_uuid = UUID(str(raw_payload["sub"]))
    except ValueError as exc:
        raise AppError(
            code="INVALID_TOKEN",
            message="Invalid authentication token subject",
            status_code=status.HTTP_401_UNAUTHORIZED,
        ) from exc

    return TokenPayload(
        sub=sub_uuid,
        role=str(raw_payload["role"]),
        token_type=expected_type,
        jti=str(raw_payload["jti"]),
        exp=int(raw_payload["exp"]),
        iat=int(raw_payload["iat"]),
    )


def hash_api_key(raw_key: str, pepper: str) -> str:
    """Hash a high-entropy token or API key using HMAC-SHA256 with the server pepper."""
    return hmac.new(
        pepper.encode("utf-8"),
        raw_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def generate_prefixed_token(prefix: str, pepper: str) -> tuple[str, str, str]:
    """Generate a high-entropy bearer token and return (raw_token, token_prefix, token_hash)."""
    raw_token = f"{prefix}{secrets.token_urlsafe(32)}"
    token_prefix = raw_token[:16]
    token_hash = hash_api_key(raw_token, pepper)
    return raw_token, token_prefix, token_hash


def generate_api_key(pepper: str) -> tuple[str, str, str]:
    """Generate a new user API key and return (raw_key, key_prefix, key_hash)."""
    raw_key, _, key_hash = generate_prefixed_token(API_KEY_RAW_PREFIX, pepper)
    return raw_key, raw_key[:12], key_hash
