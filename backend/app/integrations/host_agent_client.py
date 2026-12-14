"""Authenticated HTTP client for private Control Plane -> Host Agent communication."""

import logging
from typing import Any

import httpx

from app.integrations.vm_runtime import RuntimeOperationError

logger = logging.getLogger(__name__)


class HostAgentClient:
    """Private async client calling a Host Agent's management API."""

    def __init__(
        self,
        *,
        base_url: str,
        shared_token: str,
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._shared_token = shared_token
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _headers(self, request_id: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._shared_token}",
            "Content-Type": "application/json",
        }
        if request_id:
            headers["X-Request-ID"] = request_id
        return headers

    def _build_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout_seconds, connect=5.0),
            transport=self._transport,
        )

    async def health(self) -> dict[str, Any]:
        """Query the Host Agent health summary."""
        try:
            async with self._build_client() as client:
                resp = await client.get("/health")
                resp.raise_for_status()
                return dict(resp.json())
        except httpx.HTTPError as exc:
            raise RuntimeOperationError(
                code="HOST_AGENT_UNREACHABLE",
                message=f"Host agent health check failed ({type(exc).__name__})",
                cleanup_completed=False,
            ) from exc

    async def create_vm(self, payload: dict[str, Any], *, request_id: str) -> dict[str, Any]:
        """Send an idempotent VM create command to the Host Agent."""
        try:
            async with self._build_client() as client:
                resp = await client.post(
                    "/vms",
                    json=payload,
                    headers=self._headers(request_id),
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
        """Send an idempotent VM stop and cleanup command to the Host Agent."""
        try:
            async with self._build_client() as client:
                resp = await client.delete(
                    f"/vms/{host_vm_id}",
                    headers=self._headers(request_id),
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

    async def get_vm_status(self, host_vm_id: str) -> dict[str, Any] | None:
        """Inspect a VM on the Host Agent."""
        try:
            async with self._build_client() as client:
                resp = await client.get(
                    f"/vms/{host_vm_id}",
                    headers=self._headers(),
                )
        except httpx.HTTPError:
            return None
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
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
        """Forward a bounded execution request to the Host Agent."""
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(float(timeout_seconds) + 10.0, connect=5.0),
                transport=self._transport,
            ) as client:
                resp = await client.post(
                    f"/vms/{host_vm_id}/executions",
                    json=payload,
                    headers=self._headers(request_id),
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
                cleanup_completed=True,
            )
        return dict(resp.json())

    async def cancel_execution(
        self,
        host_vm_id: str,
        execution_id: str,
        *,
        request_id: str,
    ) -> dict[str, Any]:
        """Request cancellation of an in-flight guest execution."""
        try:
            async with self._build_client() as client:
                resp = await client.post(
                    f"/vms/{host_vm_id}/executions/{execution_id}/cancel",
                    headers=self._headers(request_id),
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
