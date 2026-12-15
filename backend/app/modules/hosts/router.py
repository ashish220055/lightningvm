"""Private internal Control Plane APIs for Host Agent auth, credentials, and lifecycle."""

import hmac
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.dependencies import get_app_settings, get_client_ip, get_db
from app.core.exceptions import AppError
from app.db.models.host import HostAgentCredential
from app.modules.hosts.schemas import (
    HostCredentialIssuedResponse,
    HostCredentialMetadataResponse,
    HostHeartbeatRequest,
    HostHeartbeatResponse,
    HostReconcileRequest,
    HostReconcileResponse,
    HostRegisterRequest,
    HostRegisterResponse,
    HostStatusUpdateRequest,
    HostSummaryResponse,
    IssueBootstrapCredentialRequest,
    IssueHostCredentialRequest,
)
from app.modules.hosts.service import (
    authenticate_host_credential,
    issue_bootstrap_credential,
    issue_host_credential,
    list_host_credentials,
    list_hosts,
    reconcile_host_vms,
    record_host_heartbeat,
    register_host,
    revoke_host_credential,
    update_host_status,
)

router = APIRouter(prefix="/internal/hosts", tags=["internal-hosts"])

_bearer = HTTPBearer(auto_error=False)


def _extract_bearer(credentials: HTTPAuthorizationCredentials | None) -> str:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise AppError(
            code="UNAUTHORIZED",
            message="Host authentication required",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )
    return credentials.credentials.strip()


def verify_host_admin_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_app_settings),
) -> None:
    """Authenticate operator/admin host management and credential issuance requests."""
    provided = _extract_bearer(credentials)
    expected = settings.host_admin_token.get_secret_value()
    if not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise AppError(
            code="UNAUTHORIZED",
            message="Invalid host administrator credentials",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )


async def get_registration_credential(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostAgentCredential:
    """Validate a bootstrap or active per-host agent credential for registration."""
    raw_token = _extract_bearer(credentials)
    return await authenticate_host_credential(
        db,
        raw_token=raw_token,
        settings=settings,
        allow_bootstrap=True,
        source_ip=get_client_ip(request),
    )


async def get_runtime_host_credential(
    host_id: UUID,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostAgentCredential:
    """Validate an active per-host agent credential and bind it strictly to host_id."""
    raw_token = _extract_bearer(credentials)
    return await authenticate_host_credential(
        db,
        raw_token=raw_token,
        settings=settings,
        allow_bootstrap=False,
        expected_host_id=host_id,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/credentials/bootstrap",
    response_model=HostCredentialIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def create_bootstrap_credential(
    payload: IssueBootstrapCredentialRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostCredentialIssuedResponse:
    """Operator-only: mint a single-use bootstrap credential for a specific agent_identity."""
    return await issue_bootstrap_credential(
        db,
        payload=payload,
        settings=settings,
        source_ip=get_client_ip(request),
    )


@router.get(
    "/{host_id}/credentials",
    response_model=list[HostCredentialMetadataResponse],
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def get_credentials(
    host_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> list[HostCredentialMetadataResponse]:
    """Operator-only: list credential metadata for a compute host."""
    return await list_host_credentials(db, host_id=host_id)


@router.post(
    "/{host_id}/credentials",
    response_model=HostCredentialIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def create_host_credential(
    host_id: UUID,
    payload: IssueHostCredentialRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostCredentialIssuedResponse:
    """Operator-only: issue an additional per-host agent credential."""
    return await issue_host_credential(
        db,
        host_id=host_id,
        payload=payload,
        settings=settings,
        source_ip=get_client_ip(request),
        rotate_existing=False,
    )


@router.post(
    "/{host_id}/credentials/rotate",
    response_model=HostCredentialIssuedResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def rotate_credentials(
    host_id: UUID,
    payload: IssueHostCredentialRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostCredentialIssuedResponse:
    """Operator-only: issue a new per-host credential and immediately revoke older ones."""
    return await issue_host_credential(
        db,
        host_id=host_id,
        payload=payload,
        settings=settings,
        source_ip=get_client_ip(request),
        rotate_existing=True,
    )


@router.delete(
    "/{host_id}/credentials/{credential_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def delete_host_credential(
    host_id: UUID,
    credential_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Operator-only: immediately revoke a host credential."""
    await revoke_host_credential(
        db,
        host_id=host_id,
        credential_id=credential_id,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/register",
    response_model=HostRegisterResponse,
    include_in_schema=False,
)
async def register(
    payload: HostRegisterRequest,
    request: Request,
    credential: HostAgentCredential = Depends(get_registration_credential),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> HostRegisterResponse:
    """Register or refresh a compute host using a scoped bootstrap or active agent credential."""
    return await register_host(
        db,
        payload,
        credential=credential,
        settings=settings,
        source_ip=get_client_ip(request),
    )


@router.post(
    "/{host_id}/heartbeat",
    response_model=HostHeartbeatResponse,
    include_in_schema=False,
)
async def heartbeat(
    host_id: UUID,
    payload: HostHeartbeatRequest,
    credential: HostAgentCredential = Depends(get_runtime_host_credential),
    db: AsyncSession = Depends(get_db),
) -> HostHeartbeatResponse:
    """Record a Host Agent capacity heartbeat bound strictly to host_id."""
    return await record_host_heartbeat(db, host_id, payload, credential=credential)


@router.post(
    "/{host_id}/reconcile",
    response_model=HostReconcileResponse,
    include_in_schema=False,
)
async def reconcile(
    host_id: UUID,
    payload: HostReconcileRequest,
    request: Request,
    credential: HostAgentCredential = Depends(get_runtime_host_credential),
    db: AsyncSession = Depends(get_db),
) -> HostReconcileResponse:
    """Reconcile Control Plane VMs against a Host Agent's local VM inventory."""
    return await reconcile_host_vms(
        db,
        host_id,
        payload,
        credential=credential,
        source_ip=get_client_ip(request),
    )


@router.get(
    "",
    response_model=list[HostSummaryResponse],
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def get_hosts(db: AsyncSession = Depends(get_db)) -> list[HostSummaryResponse]:
    """Operator-only: list registered compute hosts and their capacity reservations."""
    return await list_hosts(db)


@router.post(
    "/{host_id}/status",
    response_model=HostSummaryResponse,
    dependencies=[Depends(verify_host_admin_token)],
    include_in_schema=False,
)
async def set_host_status(
    host_id: UUID,
    payload: HostStatusUpdateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> HostSummaryResponse:
    """Operator-only: transition host operational status."""
    return await update_host_status(db, host_id, payload, source_ip=get_client_ip(request))
