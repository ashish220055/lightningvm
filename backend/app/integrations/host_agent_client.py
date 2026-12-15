"""Authenticated, mTLS-capable, HMAC-signed HTTPX client for Control Plane -> Host Agent."""

import hashlib
import hmac
import json
import logging
import secrets
import ssl
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from app.integrations.vm_runtime import RuntimeOperationError

logger = logging.getLogger(__name__)


def compute_request_signature(
    *,
    hmac_secret: str,
    method: str,
    path: str,
    timestamp: str,
    nonce: str,
    body: bytes,
) -> str:
    """Compute hex HMAC-SHA256 over canonical METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)."""
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = f"{method.upper()}{path}{timestamp}{nonce}{body_hash}"
    return hmac.new(
        hmac_secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def build_agent_client_ssl_context(
    *,
    ca_file: Path | None,
    cert_file: Path | None,
    key_file: Path | None,
) -> ssl.SSLContext | bool:
    """Build an SSLContext enforcing server certificate verification and optional mTLS."""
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


class HostAgentClient:
    """Private async client calling a Host Agent's management API."""

    def __init__(
        self,
        *,
        base_url: str,
        shared_token: str,
        hmac_secret: str = "replace-with-local-dev-host-hmac-secret-32c",
        tls_ca_file: Path | None = None,
        tls_cert_file: Path | None = None,
        tls_key_file: Path | None = None,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._shared_token = shared_token
        self._hmac_secret = hmac_secret
        self._verify: ssl.SSLContext | bool = build_agent_client_ssl_context(
            ca_file=tls_ca_file,
            cert_file=tls_cert_file,
            key_file=tls_key_file,
        )
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _signed_headers(
        self,
        *,
        method: str,
        path: str,
        body: bytes,
        request_id: str | None = None,
    ) -> dict[str, str]:
        resolved_request_id = request_id or str(uuid4())
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(16)
        signature = compute_request_signature(
            hmac_secret=self._hmac_secret,
            method=method,
            path=path,
            timestamp=timestamp,
            nonce=nonce,
            body=body,
        )
        headers = {
            "Authorization": f"Bearer {self._shared_token}",
            "X-Request-ID": resolved_request_id,
            "X-Request-Timestamp": timestamp,
            "X-Request-Nonce": nonce,
            "X-Request-Signature": signature,
        }
        if body:
            headers["Content-Type"] = "application/json"
        return headers

    def _build_client(self, *, http_timeout: httpx.Timeout | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=http_timeout or httpx.Timeout(self.timeout_seconds, connect=5.0),
            verify=self._verify,
            transport=self._transport,
        )

    async def _send_signed(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        request_id: str | None = None,
        http_timeout: httpx.Timeout | None = None,
    ) -> httpx.Response:
        body = (
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
            if payload is not None
            else b""
        )
        headers = self._signed_headers(
            method=method,
            path=path,
            body=body,
            request_id=request_id,
        )
        try:
            async with self._build_client(http_timeout=http_timeout) as client:
                return await client.request(
                    method=method,
                    url=path,
                    content=body if body else None,
                    headers=headers,
                )
        except ssl.SSLError as exc:
            # Post-handshake TLS 1.3 alerts on Linux/OpenSSL 3 can surface outside httpx.HTTPError
            raise httpx.ConnectError(
                f"TLS/mTLS verification failed ({type(exc).__name__})"
            ) from exc

    async def health(self, *, request_id: str | None = None) -> dict[str, Any]:
        """Query the Host Agent health summary."""
        try:
            resp = await self._send_signed("GET", "/health", request_id=request_id)
            resp.raise_for_status()
            return dict(resp.json())
        except httpx.HTTPError as exc:
            raise RuntimeOperationError(
                code="HOST_AGENT_UNREACHABLE",
                message=f"Host agent health check failed ({type(exc).__name__})",
                cleanup_completed=False,
            ) from exc

    async def create_vm(self, payload: dict[str, Any], *, request_id: str) -> dict[str, Any]:
        """Send an idempotent, signed VM create command to the Host Agent."""
        try:
            resp = await self._send_signed(
                "POST",
                "/vms",
                payload=payload,
                request_id=request_id,
            )
        except httpx.TimeoutException as exc:
            logger.warning("host_agent_create_timeout", extra={"request_id": request_id})
            raise RuntimeOperationError(
                code="HOST_AGENT_TIMEOUT",
                message="Host agent create request timed out",
                cleanup_completed=False,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "host_agent_create_http_error",
                extra={"request_id": request_id, "error_type": type(exc).__name__},
            )
            raise RuntimeOperationError(
                code="HOST_AGENT_UNREACHABLE",
                message="Failed to reach Host Agent",
                cleanup_completed=False,
            ) from exc

        if resp.status_code >= 400:
            err_code, err_msg = _extract_agent_error(resp, default_code="HOST_AGENT_CREATE_FAILED")
            raise RuntimeOperationError(
                code=err_code,
                message=err_msg,
                cleanup_completed=resp.status_code < 500,
            )

        return dict(resp.json())

    async def stop_vm(self, host_vm_id: str, *, request_id: str) -> dict[str, Any]:
        """Send an idempotent, signed VM stop and cleanup command to the Host Agent."""
        try:
            resp = await self._send_signed(
                "DELETE",
                f"/vms/{host_vm_id}",
                request_id=request_id,
            )
        except httpx.HTTPError as exc:
            raise RuntimeOperationError(
                code="HOST_AGENT_STOP_FAILED",
                message=f"Failed to stop VM on Host Agent ({type(exc).__name__})",
                cleanup_completed=False,
            ) from exc

        if resp.status_code >= 400 and resp.status_code != 404:
            err_code, err_msg = _extract_agent_error(resp, default_code="HOST_AGENT_STOP_FAILED")
            raise RuntimeOperationError(
                code=err_code,
                message=err_msg,
                cleanup_completed=False,
            )

        if resp.status_code == 404:
            return {"host_vm_id": host_vm_id, "cleaned_up": True}
        return dict(resp.json())

    async def get_vm_status(
        self, host_vm_id: str, *, request_id: str | None = None
    ) -> dict[str, Any] | None:
        """Inspect a VM on the Host Agent with signed tracing headers."""
        try:
            resp = await self._send_signed(
                "GET",
                f"/vms/{host_vm_id}",
                request_id=request_id,
            )
        except httpx.HTTPError:
            return None
        if resp.status_code == 404 or resp.status_code >= 400:
            return None
        return dict(resp.json())

    async def execute_command(
        self,
        host_vm_id: str,
        payload: dict[str, Any],
        *,
        timeout_seconds: int,
        request_id: str,
    ) -> dict[str, Any]:
        """Forward a bounded, signed execution request to the Host Agent."""
        try:
            resp = await self._send_signed(
                "POST",
                f"/vms/{host_vm_id}/executions",
                payload=payload,
                request_id=request_id,
                http_timeout=httpx.Timeout(float(timeout_seconds) + 10.0, connect=5.0),
            )
        except httpx.TimeoutException as exc:
            raise RuntimeOperationError(
                code="EXECUTION_AGENT_TIMEOUT",
                message="Host agent execution request timed out",
                cleanup_completed=False,
            ) from exc
        except httpx.HTTPError as exc:
            raise RuntimeOperationError(
                code="HOST_AGENT_UNREACHABLE",
                message=f"Failed to reach Host Agent ({type(exc).__name__})",
                cleanup_completed=False,
            ) from exc

        if resp.status_code >= 400:
            err_code, err_msg = _extract_agent_error(resp, default_code="EXECUTION_FAILED")
            raise RuntimeOperationError(
                code=err_code,
                message=err_msg,
                cleanup_completed=resp.status_code < 500,
            )
        return dict(resp.json())

    async def cancel_execution(
        self,
        host_vm_id: str,
        execution_id: str,
        *,
        request_id: str,
    ) -> dict[str, Any]:
        """Request signed cancellation of an in-flight guest execution."""
        try:
            resp = await self._send_signed(
                "POST",
                f"/vms/{host_vm_id}/executions/{execution_id}/cancel",
                request_id=request_id,
            )
        except httpx.HTTPError as exc:
            raise RuntimeOperationError(
                code="HOST_AGENT_UNREACHABLE",
                message=f"Failed to cancel execution on Host Agent ({type(exc).__name__})",
                cleanup_completed=False,
            ) from exc

        if resp.status_code >= 400:
            err_code, err_msg = _extract_agent_error(resp, default_code="EXECUTION_CANCEL_FAILED")
            raise RuntimeOperationError(code=err_code, message=err_msg, cleanup_completed=True)
        return dict(resp.json())


def _extract_agent_error(resp: httpx.Response, *, default_code: str) -> tuple[str, str]:
    try:
        data = resp.json()
        if isinstance(data, dict):
            if "error" in data and isinstance(data["error"], dict):
                return (
                    str(data["error"].get("code", default_code)),
                    str(data["error"].get("message", "Host agent rejected request")),
                )
            if "detail" in data:
                return default_code, str(data["detail"])
    except ValueError:
        pass
    return default_code, f"Host agent returned HTTP {resp.status_code}"
