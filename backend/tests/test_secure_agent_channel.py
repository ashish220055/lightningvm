"""Integration tests for mTLS HostAgentClient, per-host revocable creds, and exec idempotency."""

import asyncio
import ipaddress
import ssl
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.db.models.audit import AuditLog
from app.db.models.execution import Execution
from app.db.models.host import HostAgentCredential
from app.db.session import create_engine_and_sessionmaker
from app.integrations.host_agent_client import HostAgentClient
from app.integrations.vm_runtime import RuntimeOperationError

pytestmark = pytest.mark.usefixtures("clean_state")


def _generate_ca(common_name: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _generate_leaf(
    *,
    ca_key,
    ca_cert,
    common_name: str,
    not_before: datetime,
    not_after: datetime,
    san_ips: list[str] | None = None,
    san_dns: list[str] | None = None,
):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
    )
    alt_names: list[x509.GeneralName] = []
    for dns in san_dns or []:
        alt_names.append(x509.DNSName(dns))
    for ip_str in san_ips or []:
        alt_names.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
    if alt_names:
        builder = builder.add_extension(x509.SubjectAlternativeName(alt_names), critical=False)
    cert = builder.sign(ca_key, hashes.SHA256())
    return key, cert


def _write_pem(path: Path, cert, key=None) -> Path:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if key is not None:
        key_path = path.with_suffix(".key")
        key_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        return key_path
    return path


def _start_mtls_server(*, ca_file: Path, server_cert: Path, server_key: Path):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ready","mtls":true}')

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(ca_file))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(certfile=str(server_cert), keyfile=str(server_key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


async def test_mtls_host_agent_client_verifies_real_certificates(tmp_path: Path) -> None:
    """HostAgentClient succeeds only with valid mTLS certs/CA and rejects missing/expired/rogue."""
    now = datetime.now(UTC)
    ca_key, ca_cert = _generate_ca("LightningVM Test CA")
    rogue_key, rogue_cert = _generate_ca("Rogue CA")

    srv_key, srv_cert = _generate_leaf(
        ca_key=ca_key,
        ca_cert=ca_cert,
        common_name="host-agent",
        not_before=now - timedelta(days=1),
        not_after=now + timedelta(days=10),
        san_ips=["127.0.0.1"],
        san_dns=["localhost"],
    )
    cli_key, cli_cert = _generate_leaf(
        ca_key=ca_key,
        ca_cert=ca_cert,
        common_name="control-plane",
        not_before=now - timedelta(days=1),
        not_after=now + timedelta(days=10),
    )
    exp_key, exp_cert = _generate_leaf(
        ca_key=ca_key,
        ca_cert=ca_cert,
        common_name="expired-control-plane",
        not_before=now - timedelta(days=10),
        not_after=now - timedelta(days=1),
    )
    untrusted_key, untrusted_cert = _generate_leaf(
        ca_key=rogue_key,
        ca_cert=rogue_cert,
        common_name="rogue-client",
        not_before=now - timedelta(days=1),
        not_after=now + timedelta(days=10),
    )

    ca_pem = _write_pem(tmp_path / "ca.pem", ca_cert)
    rogue_pem = _write_pem(tmp_path / "rogue-ca.pem", rogue_cert)
    srv_cert_pem = tmp_path / "server.pem"
    srv_key_pem = _write_pem(srv_cert_pem, srv_cert, srv_key)
    cli_cert_pem = tmp_path / "client.pem"
    cli_key_pem = _write_pem(cli_cert_pem, cli_cert, cli_key)
    exp_cert_pem = tmp_path / "expired.pem"
    exp_key_pem = _write_pem(exp_cert_pem, exp_cert, exp_key)
    untrusted_cert_pem = tmp_path / "untrusted.pem"
    untrusted_key_pem = _write_pem(untrusted_cert_pem, untrusted_cert, untrusted_key)

    server, thread = _start_mtls_server(
        ca_file=ca_pem,
        server_cert=srv_cert_pem,
        server_key=srv_key_pem,
    )
    port = server.server_address[1]
    base_url = f"https://127.0.0.1:{port}"

    try:
        # 1. Valid CA + valid client mTLS cert
        ok_client = HostAgentClient(
            base_url=base_url,
            shared_token="tok",
            hmac_secret="hmac-secret-for-test-only-32-chars!!",
            tls_ca_file=ca_pem,
            tls_cert_file=cli_cert_pem,
            tls_key_file=cli_key_pem,
        )
        health = await ok_client.health()
        assert health["mtls"] is True

        # 2. Missing client cert rejected by server CERT_REQUIRED
        no_cert_client = HostAgentClient(
            base_url=base_url,
            shared_token="tok",
            tls_ca_file=ca_pem,
        )
        with pytest.raises(RuntimeOperationError):
            await no_cert_client.health()

        # 3. Expired client cert rejected
        expired_client = HostAgentClient(
            base_url=base_url,
            shared_token="tok",
            tls_ca_file=ca_pem,
            tls_cert_file=exp_cert_pem,
            tls_key_file=exp_key_pem,
        )
        with pytest.raises(RuntimeOperationError):
            await expired_client.health()

        # 4. Untrusted CA client cert rejected
        untrusted_client = HostAgentClient(
            base_url=base_url,
            shared_token="tok",
            tls_ca_file=ca_pem,
            tls_cert_file=untrusted_cert_pem,
            tls_key_file=untrusted_key_pem,
        )
        with pytest.raises(RuntimeOperationError):
            await untrusted_client.health()

        # 5. Client rejects server when configured with wrong CA
        wrong_ca_client = HostAgentClient(
            base_url=base_url,
            shared_token="tok",
            tls_ca_file=rogue_pem,
            tls_cert_file=cli_cert_pem,
            tls_key_file=cli_key_pem,
        )
        with pytest.raises(RuntimeOperationError):
            await wrong_ca_client.health()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


async def test_per_host_credential_lifecycle_impersonation_and_rotation(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """Verify scoped bootstrap, single-use exchange, host binding, rotation, expiry, revoke."""
    admin_hdr = {"Authorization": f"Bearer {test_settings.host_admin_token.get_secret_value()}"}

    # Unregistered host cannot self-register without scoped bootstrap token
    rogue_reg = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": "Bearer lvm_boot_not_real"},
        json={
            "name": "rogue",
            "agent_identity": "agent-rogue",
            "total_vcpu": 4,
            "total_memory_mb": 4096,
        },
    )
    assert rogue_reg.status_code == 401

    # Issue bootstrap tokens for Host A and Host B
    boot_a = await client.post(
        "/internal/hosts/credentials/bootstrap",
        headers=admin_hdr,
        json={"agent_identity": "agent-a", "expires_in_minutes": 15},
    )
    boot_b = await client.post(
        "/internal/hosts/credentials/bootstrap",
        headers=admin_hdr,
        json={"agent_identity": "agent-b", "expires_in_minutes": 15},
    )
    assert boot_a.status_code == 201 and boot_b.status_code == 201
    boot_a_token = boot_a.json()["token"]
    boot_b_token = boot_b.json()["token"]

    # Identity mismatch rejected on registration
    wrong_id_reg = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {boot_a_token}"},
        json={
            "name": "host-b",
            "agent_identity": "agent-b",
            "total_vcpu": 4,
            "total_memory_mb": 4096,
        },
    )
    assert wrong_id_reg.status_code == 403
    assert wrong_id_reg.json()["error"]["code"] == "AGENT_IDENTITY_MISMATCH"

    # Bootstrap token cannot be used for runtime heartbeat directly
    boot_hb = await client.post(
        "/internal/hosts/00000000-0000-0000-0000-000000000001/heartbeat",
        headers={"Authorization": f"Bearer {boot_a_token}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert boot_hb.status_code == 403

    # Host A and Host B register and exchange bootstrap tokens for per-host agent tokens
    reg_a = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {boot_a_token}"},
        json={
            "name": "host-a",
            "agent_identity": "agent-a",
            "total_vcpu": 4,
            "total_memory_mb": 4096,
        },
    )
    reg_b = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {boot_b_token}"},
        json={
            "name": "host-b",
            "agent_identity": "agent-b",
            "total_vcpu": 4,
            "total_memory_mb": 4096,
        },
    )
    assert reg_a.status_code == 200 and reg_b.status_code == 200
    host_a_id = reg_a.json()["host_id"]
    host_b_id = reg_b.json()["host_id"]
    token_a = reg_a.json()["agent_token"]
    token_b = reg_b.json()["agent_token"]
    cred_a_id = reg_a.json()["credential_id"]

    # Replaying consumed single-use bootstrap token fails
    replay_boot = await client.post(
        "/internal/hosts/register",
        headers={"Authorization": f"Bearer {boot_a_token}"},
        json={
            "name": "host-a",
            "agent_identity": "agent-a",
            "total_vcpu": 4,
            "total_memory_mb": 4096,
        },
    )
    assert replay_boot.status_code == 401
    assert replay_boot.json()["error"]["code"] == "AGENT_CREDENTIAL_REVOKED"

    # Host A attempting to impersonate Host B on heartbeat or reconcile is denied + audited
    impersonate_hb = await client.post(
        f"/internal/hosts/{host_b_id}/heartbeat",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert impersonate_hb.status_code == 403
    assert impersonate_hb.json()["error"]["code"] == "HOST_IDENTITY_MISMATCH"

    impersonate_rec = await client.post(
        f"/internal/hosts/{host_b_id}/reconcile",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"active_host_vm_ids": []},
    )
    assert impersonate_rec.status_code == 403

    # Rotate Host A credential -> old token revoked immediately, new token succeeds
    rot = await client.post(
        f"/internal/hosts/{host_a_id}/credentials/rotate",
        headers=admin_hdr,
        json={"expires_in_days": 30},
    )
    assert rot.status_code == 201
    new_token_a = rot.json()["token"]
    new_cred_a_id = rot.json()["id"]
    assert new_token_a != token_a

    old_hb = await client.post(
        f"/internal/hosts/{host_a_id}/heartbeat",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert old_hb.status_code == 401
    assert old_hb.json()["error"]["code"] == "AGENT_CREDENTIAL_REVOKED"

    new_hb = await client.post(
        f"/internal/hosts/{host_a_id}/heartbeat",
        headers={"Authorization": f"Bearer {new_token_a}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert new_hb.status_code == 200

    # Mark Host B credential expired in DB -> rejected with AGENT_CREDENTIAL_EXPIRED
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            cred_b = await db.scalar(
                select(HostAgentCredential).where(HostAgentCredential.host_id == UUID(host_b_id))
            )
            assert cred_b is not None
            cred_b.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            await db.commit()
    finally:
        await engine.dispose()

    exp_hb = await client.post(
        f"/internal/hosts/{host_b_id}/heartbeat",
        headers={"Authorization": f"Bearer {token_b}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert exp_hb.status_code == 401
    assert exp_hb.json()["error"]["code"] == "AGENT_CREDENTIAL_EXPIRED"

    # Explicit revocation works immediately
    rev = await client.delete(
        f"/internal/hosts/{host_a_id}/credentials/{new_cred_a_id}",
        headers=admin_hdr,
    )
    assert rev.status_code == 204
    rev_hb = await client.post(
        f"/internal/hosts/{host_a_id}/heartbeat",
        headers={"Authorization": f"Bearer {new_token_a}"},
        json={"available_vcpu": 4, "available_memory_mb": 4096, "running_vm_count": 0},
    )
    assert rev_hb.status_code == 401

    # Verify audit records exist and raw tokens never leaked into audit logs
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            audits = list((await db.scalars(select(AuditLog))).all())
            actions = {a.action for a in audits}
            assert "host.impersonation_denied" in actions
            assert "host_credential.rotated" in actions
            assert "host_credential.revoked" in actions
            assert cred_a_id is not None
            for a in audits:
                serialized = str(a.details or "")
                assert boot_a_token not in serialized
                assert new_token_a not in serialized
    finally:
        await engine.dispose()


async def test_control_plane_execution_idempotency_and_concurrency(
    client: AsyncClient,
    test_settings: Settings,
) -> None:
    """POST /vms/{id}/executions deduplicates Idempotency-Key across retries and races."""
    await client.post(
        "/api/v1/auth/register",
        json={"email": "idem-exec@example.com", "password": "StrongPassword123!"},
    )
    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "idem-exec@example.com", "password": "StrongPassword123!"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    vm_res = await client.post(
        "/api/v1/vms",
        headers={**headers, "Idempotency-Key": "vm-idem-1"},
        json={"profile": "small", "image": "python-slim-v1"},
    )
    assert vm_res.status_code == 202
    vm_id = vm_res.json()["id"]

    # Wait until ready
    for _ in range(100):
        detail = await client.get(f"/api/v1/vms/{vm_id}", headers=headers)
        if detail.json()["status"] == "ready":
            break
        await asyncio.sleep(0.01)

    # Concurrent duplicate execution submissions with identical Idempotency-Key
    r1, r2 = await asyncio.gather(
        client.post(
            f"/api/v1/vms/{vm_id}/executions",
            headers={**headers, "Idempotency-Key": "exec-key-1"},
            json={"command": 'python3 -c "print(42)"', "timeout_seconds": 10},
        ),
        client.post(
            f"/api/v1/vms/{vm_id}/executions",
            headers={**headers, "Idempotency-Key": "exec-key-1"},
            json={"command": 'python3 -c "print(42)"', "timeout_seconds": 10},
        ),
    )
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["id"] == r2.json()["id"]

    # Wait until completed, then retry again -> still returns original execution ID
    exec_id = r1.json()["id"]
    for _ in range(100):
        st = await client.get(f"/api/v1/executions/{exec_id}", headers=headers)
        if st.json()["status"] == "succeeded":
            break
        await asyncio.sleep(0.01)

    replay = await client.post(
        f"/api/v1/vms/{vm_id}/executions",
        headers={**headers, "Idempotency-Key": "exec-key-1"},
        json={"command": 'python3 -c "print(42)"', "timeout_seconds": 10},
    )
    assert replay.status_code == 202
    assert replay.json()["id"] == exec_id

    # Same Idempotency-Key with altered command -> 409 IDEMPOTENCY_CONFLICT
    conflict = await client.post(
        f"/api/v1/vms/{vm_id}/executions",
        headers={**headers, "Idempotency-Key": "exec-key-1"},
        json={"command": 'python3 -c "print(99)"', "timeout_seconds": 10},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

    # Confirm only 1 row stored in DB
    engine, session_factory = create_engine_and_sessionmaker(test_settings)
    try:
        async with session_factory() as db:
            rows = list(
                (await db.scalars(select(Execution).where(Execution.vm_id == UUID(vm_id)))).all()
            )
            assert len(rows) == 1
    finally:
        await engine.dispose()
