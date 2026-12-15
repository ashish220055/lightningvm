"""Private FastAPI service for the LightningVM Linux/KVM Host Agent."""

import asyncio
import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import redis.asyncio as aioredis
import uvicorn
from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from app.config import HostAgentSettings, get_agent_settings
from app.control_plane_client import ControlPlaneReporter
from app.execution_store import DurableExecutionStore
from app.firecracker import AgentOperationError, FirecrackerManager
from app.kvm import probe_kvm_capabilities
from app.metrics import AGENT_METRICS_REGISTRY
from app.security import uvicorn_ssl_kwargs, verify_signed_agent_request

_bearer = HTTPBearer(auto_error=False)


class AgentExecuteRequest(BaseModel):
    """Control Plane command to execute a bounded script inside a microVM."""

    execution_id: str = Field(min_length=1, max_length=64)
    command: str = Field(min_length=1, max_length=65536)
    timeout_seconds: int = Field(default=10, ge=1, le=300)
    max_output_bytes: int = Field(default=65536, ge=256, le=262144)


class AgentCreateVmRequest(BaseModel):
    """Control Plane command to boot a microVM on this host."""

    vm_id: str = Field(min_length=1, max_length=64)
    request_id: str = Field(min_length=1, max_length=128)
    profile_name: str = Field(min_length=1, max_length=50)
    vcpu: int = Field(gt=0)
    memory_mb: int = Field(gt=0)
    disk_mb: int = Field(gt=0)
    image_name: str = Field(min_length=1, max_length=100)
    image_version: str = Field(min_length=1, max_length=50)
    kernel_digest: str = Field(min_length=1, max_length=128)
    rootfs_digest: str = Field(min_length=1, max_length=128)


async def _verify_agent_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    settings: HostAgentSettings = request.app.state.settings
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AgentOperationError("UNAUTHORIZED", "Authentication required", status_code=401)
    expected = settings.shared_token.get_secret_value().encode("utf-8")
    provided = credentials.credentials.strip().encode("utf-8")
    if not hmac.compare_digest(provided, expected):
        raise AgentOperationError("UNAUTHORIZED", "Invalid agent token", status_code=401)

    await verify_signed_agent_request(
        request,
        settings=settings,
        redis_client=getattr(request.app.state, "redis", None),
    )


def create_agent_app(
    settings: HostAgentSettings | None = None,
    *,
    redis_client: Any | None = None,
) -> FastAPI:
    """Create the Host Agent FastAPI application."""
    resolved = settings or get_agent_settings()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        manager = FirecrackerManager(resolved)
        exec_store = DurableExecutionStore(resolved.workspaces_dir / "host_agent_state.db")
        exec_store.mark_interrupted_on_startup()
        active_ids = await manager.reconcile_on_startup()
        reporter = ControlPlaneReporter(resolved, manager)

        owned_redis = False
        active_redis = redis_client
        if active_redis is None and resolved.require_replay_protection:
            active_redis = aioredis.from_url(resolved.redis_url, decode_responses=True)
            owned_redis = True

        app_instance.state.settings = resolved
        app_instance.state.manager = manager
        app_instance.state.exec_store = exec_store
        app_instance.state.reporter = reporter
        app_instance.state.redis = active_redis

        heartbeat_task: asyncio.Task[None] | None = None
        if resolved.enable_control_plane_sync:
            heartbeat_task = asyncio.create_task(reporter.run_heartbeat_loop(active_ids))

        try:
            yield
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            if owned_redis and active_redis is not None:
                await active_redis.aclose()

    app_instance = FastAPI(
        title="LightningVM Host Agent",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    @app_instance.exception_handler(AgentOperationError)
    async def handle_agent_error(_request: Request, exc: AgentOperationError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app_instance.get("/health")
    async def health(request: Request) -> dict[str, object]:
        caps = probe_kvm_capabilities(resolved.firecracker_bin)
        active_vms = await request.app.state.manager.list_active_vms()
        return {
            "status": "ready" if caps.is_ready else "degraded",
            "kvm_available": caps.kvm_rw,
            "vhost_vsock_available": caps.vsock_rw,
            "firecracker_available": caps.firecracker_exists,
            "firecracker_version": caps.firecracker_version,
            "running_vm_count": len(active_vms),
        }

    @app_instance.get("/metrics")
    async def metrics() -> Response:
        return Response(
            content=generate_latest(AGENT_METRICS_REGISTRY),
            media_type=CONTENT_TYPE_LATEST,
        )

    @app_instance.get("/vms", dependencies=[Depends(_verify_agent_auth)])
    async def list_vms(request: Request) -> list[dict[str, object]]:
        return await request.app.state.manager.list_active_vms()

    @app_instance.post(
        "/vms",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(_verify_agent_auth)],
    )
    async def create_vm(payload: AgentCreateVmRequest, request: Request) -> dict[str, object]:
        managed = await request.app.state.manager.create_vm(
            vm_id=payload.vm_id,
            profile_name=payload.profile_name,
            vcpu=payload.vcpu,
            memory_mb=payload.memory_mb,
            image_name=payload.image_name,
            image_version=payload.image_version,
            kernel_digest=payload.kernel_digest,
            rootfs_digest=payload.rootfs_digest,
        )
        return {
            "host_vm_id": managed.host_vm_id,
            "status": "ready",
            "runtime_mode": "firecracker",
            "is_simulated": False,
        }

    @app_instance.get("/vms/{host_vm_id}", dependencies=[Depends(_verify_agent_auth)])
    async def get_vm(host_vm_id: str, request: Request) -> dict[str, object]:
        vm = await request.app.state.manager.get_vm(host_vm_id)
        if vm is None:
            raise AgentOperationError("VM_NOT_FOUND", "VM not found on host", status_code=404)
        return vm

    @app_instance.delete("/vms/{host_vm_id}", dependencies=[Depends(_verify_agent_auth)])
    async def delete_vm(host_vm_id: str, request: Request) -> dict[str, object]:
        cleaned = await request.app.state.manager.stop_vm(host_vm_id)
        return {"host_vm_id": host_vm_id, "cleaned_up": cleaned}

    @app_instance.post(
        "/vms/{host_vm_id}/executions",
        dependencies=[Depends(_verify_agent_auth)],
    )
    async def execute_in_vm(
        host_vm_id: str,
        payload: AgentExecuteRequest,
        request: Request,
    ) -> Response:
        store: DurableExecutionStore = request.app.state.exec_store
        decision = store.claim_or_get(
            execution_id=payload.execution_id,
            host_vm_id=host_vm_id,
            command=payload.command,
            timeout_seconds=payload.timeout_seconds,
            max_output_bytes=payload.max_output_bytes,
        )
        if decision.action == "conflict":
            raise AgentOperationError(
                "EXECUTION_ID_CONFLICT",
                "execution_id already exists with different command parameters",
                status_code=409,
            )
        if decision.action == "unresolved":
            raise AgentOperationError(
                "EXECUTION_DUPLICATE_UNRESOLVED",
                "Duplicate execution cannot be safely replayed after interruption",
                status_code=409,
            )
        if decision.action == "completed" and decision.cached_result is not None:
            return JSONResponse(status_code=200, content=decision.cached_result)
        if decision.action == "running":
            return JSONResponse(
                status_code=202,
                content={
                    "status": "running",
                    "exit_code": None,
                    "stdout": "",
                    "stderr": "",
                    "duration_ms": 0,
                    "truncated": False,
                },
            )

        try:
            result = await request.app.state.manager.execute_command(
                host_vm_id,
                execution_id=payload.execution_id,
                command=payload.command,
                timeout_seconds=payload.timeout_seconds,
                max_output_bytes=payload.max_output_bytes,
            )
        except Exception:
            store.mark_unresolved(execution_id=payload.execution_id)
            raise

        store.mark_completed(execution_id=payload.execution_id, result=result)
        return JSONResponse(status_code=200, content=result)

    @app_instance.post(
        "/vms/{host_vm_id}/executions/{execution_id}/cancel",
        dependencies=[Depends(_verify_agent_auth)],
    )
    async def cancel_in_vm(
        host_vm_id: str,
        execution_id: str,
        request: Request,
    ) -> dict[str, object]:
        return await request.app.state.manager.cancel_execution(
            host_vm_id,
            execution_id=execution_id,
        )

    return app_instance


def run_server() -> None:
    """Launch Host Agent Uvicorn server with configured TLS/mTLS options."""
    settings = get_agent_settings()
    uvicorn.run(
        create_agent_app(settings),
        host=settings.bind_host,
        port=settings.bind_port,
        **uvicorn_ssl_kwargs(settings),
    )


app = create_agent_app()

if __name__ == "__main__":
    run_server()
