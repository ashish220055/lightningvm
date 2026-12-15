"""TLS/mTLS helpers, HMAC-SHA256 request verification, and Redis nonce replay protection."""

from __future__ import annotations

import hashlib
import hmac
import ssl
import time
from pathlib import Path
from typing import Any

from fastapi import Request

from app.config import HostAgentSettings
from app.firecracker import AgentOperationError


def compute_request_signature(
    *,
    hmac_secret: str,
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    """Compute canonical HMAC-SHA256 digest: METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)."""
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{method.upper()}{path}{timestamp}{nonce}{body_hash}"
    return hmac.new(
        hmac_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def build_client_ssl_context(
    *,
    ca_file: Path | None,
    cert_file: Path | None,
    key_file: Path | None,
) -> ssl.SSLContext | bool:
    """Build client SSLContext for Host Agent -> Control Plane HTTPS/mTLS."""
    if ca_file is None and cert_file is None and key_file is None:
        return True
    ctx = ssl.create_default_context(
        ssl.Purpose.SERVER_AUTH,
        cafile=str(ca_file) if ca_file is not None else None,
    )
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if cert_file is not None and key_file is not None:
        ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    return ctx


def build_server_ssl_context(
    *,
    ca_file: Path | None,
    cert_file: Path,
    key_file: Path,
    require_mtls: bool = True,
) -> ssl.SSLContext:
    """Build server SSLContext verifying incoming Control Plane client certificates."""
    ctx = ssl.create_default_context(
        ssl.Purpose.CLIENT_AUTH,
        cafile=str(ca_file) if ca_file is not None else None,
    )
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
    if require_mtls:
        ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def uvicorn_ssl_kwargs(settings: HostAgentSettings) -> dict[str, Any]:
    """Return Uvicorn TLS/mTLS keyword arguments from HostAgentSettings."""
    if settings.tls_cert_file is None or settings.tls_key_file is None:
        return {}
    kwargs: dict[str, Any] = {
        "ssl_certfile": str(settings.tls_cert_file),
        "ssl_keyfile": str(settings.tls_key_file),
        "ssl_version": ssl.PROTOCOL_TLS_SERVER,
    }
    if settings.tls_ca_file is not None:
        kwargs["ssl_ca_certs"] = str(settings.tls_ca_file)
    if settings.require_mtls:
        kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
    return kwargs


async def verify_signed_agent_request(
    request: Request,
    *,
    settings: HostAgentSettings,
    redis_client: Any,
) -> None:
    """Enforce bearer token, HMAC-SHA256 signature, clock drift, and Redis nonce replay checks."""
    req_id = (request.headers.get("X-Request-ID") or "").strip()
    if not req_id or len(req_id) > 128:
        raise AgentOperationError(
            "MISSING_REQUEST_ID",
            "X-Request-ID header is required",
            status_code=400,
        )

    raw_ts = (request.headers.get("X-Request-Timestamp") or "").strip()
    nonce = (request.headers.get("X-Request-Nonce") or "").strip()
    provided_sig = (request.headers.get("X-Request-Signature") or "").strip().lower()
    if not raw_ts or not nonce or not provided_sig:
        raise AgentOperationError(
            "MISSING_REQUEST_SIGNATURE",
            "Signed request headers (timestamp, nonce, signature) are required",
            status_code=401,
        )
    if len(nonce) > 128:
        raise AgentOperationError("INVALID_NONCE", "Invalid request nonce", status_code=400)

    try:
        req_ts = int(raw_ts)
    except ValueError as exc:
        raise AgentOperationError(
            "INVALID_REQUEST_TIMESTAMP",
            "Malformed X-Request-Timestamp header",
            status_code=401,
        ) from exc

    now_ts = int(time.time())
    drift = now_ts - req_ts
    if drift > settings.max_clock_skew_seconds:
        raise AgentOperationError(
            "REQUEST_TIMESTAMP_EXPIRED",
            "Request timestamp exceeded allowed clock drift",
            status_code=401,
        )
    if -drift > settings.max_clock_skew_seconds:
        raise AgentOperationError(
            "REQUEST_TIMESTAMP_FUTURE",
            "Request timestamp is too far in the future",
            status_code=401,
        )

    body = await request.body()
    path = request.url.path
    if request.url.query:
        path = f"{path}?{request.url.query}"

    expected_sig = compute_request_signature(
        hmac_secret=settings.hmac_secret.get_secret_value(),
        method=request.method,
        path=path,
        timestamp=raw_ts,
        nonce=nonce,
        body=body,
    )
    if not hmac.compare_digest(provided_sig.encode("utf-8"), expected_sig.encode("utf-8")):
        raise AgentOperationError(
            "INVALID_REQUEST_SIGNATURE",
            "HMAC request signature verification failed",
            status_code=401,
        )

    if settings.require_replay_protection:
        if redis_client is None:
            raise AgentOperationError(
                "REPLAY_PROTECTION_UNAVAILABLE",
                "Replay protection store is unavailable",
                status_code=503,
            )
        nonce_key = f"lightningvm:agent_nonce:{nonce}"
        ttl = settings.max_clock_skew_seconds * 2
        try:
            stored = await redis_client.set(nonce_key, "1", ex=ttl, nx=True)
        except Exception as exc:
            raise AgentOperationError(
                "REPLAY_PROTECTION_UNAVAILABLE",
                f"Replay protection Redis check failed ({type(exc).__name__})",
                status_code=503,
            ) from exc

        if not stored:
            raise AgentOperationError(
                "NONCE_REPLAYED",
                "Request nonce has already been consumed",
                status_code=401,
            )
