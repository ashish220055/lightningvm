"""Security and idempotency tests for Host Agent: mTLS, HMAC, Redis replay, SQLite dedup."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from app.config import HostAgentSettings
from app.execution_store import DurableExecutionStore
from app.main import create_agent_app
from app.security import build_client_ssl_context, compute_request_signature, uvicorn_ssl_kwargs


class InMemoryAsyncRedis:
    """Minimal atomic async Redis test double supporting SET NX EX."""

    def __init__(self, *, fail: bool = False) -> None:
        self._keys: dict[str, float] = {}
        self._fail = fail

    async def set(self, key: str, value: str, *, ex: int | None = None, nx: bool = False) -> bool:
        if self._fail:
            raise ConnectionError("Redis unavailable")
        now = time.monotonic()
        expired = [k for k, exp_at in self._keys.items() if exp_at <= now]
        for k in expired:
            del self._keys[k]
        if nx and key in self._keys:
            return False
        ttl = float(ex if ex is not None else 60)
        self._keys[key] = now + ttl
        return True

    async def aclose(self) -> None:
        return None


def _signed_headers(
    *,
    method: str,
    path: str,
    body: bytes = b"",
    bearer_token: str = "agent-bearer-secret",
    hmac_secret: str = "agent-hmac-secret-32-chars-minimum!!",
    timestamp: str | None = None,
    nonce: str | None = None,
    request_id: str | None = "req-test-1",
    signature: str | None = None,
) -> dict[str, str]:
    ts = timestamp if timestamp is not None else str(int(time.time()))
    nc = nonce if nonce is not None else secrets.token_hex(16)
    sig = signature or compute_request_signature(
        hmac_secret=hmac_secret,
        method=method,
        path=path,
        timestamp=ts,
        nonce=nc,
        body=body,
    )
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "X-Request-Timestamp": ts,
        "X-Request-Nonce": nc,
        "X-Request-Signature": sig,
    }
    if request_id is not None:
        headers["X-Request-ID"] = request_id
    if body:
        headers["Content-Type"] = "application/json"
    return headers


def _gen_ca(cn: str):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _gen_leaf(ca_key, ca_cert, cn: str, *, days_offset_start: int = -1, days_offset_end: int = 10):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=days_offset_start))
        .not_valid_after(now + timedelta(days=days_offset_end))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return key, cert


def _save_pem(cert_path: Path, cert, key=None) -> Path:
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    if key is not None:
        k_path = cert_path.with_suffix(".key")
        k_path.write_bytes(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        return k_path
    return cert_path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_host_agent_production_validation_rejects_insecure_config(tmp_path: Path) -> None:
    """Production settings fail closed if HTTP or weak secrets or missing mTLS certs."""
    with pytest.raises(ValueError):
        HostAgentSettings(environment="production")

    ca = tmp_path / "ca.pem"
    cert = tmp_path / "srv.pem"
    key = tmp_path / "srv.key"
    for p in (ca, cert, key):
        p.write_text("dummy", encoding="utf-8")

    # Rejects http control_plane_url in production
    with pytest.raises(ValueError):
        HostAgentSettings(
            environment="production",
            control_plane_url="http://10.10.0.1:8000",
            shared_token="prod-agent-token-strong-1234567890",
            hmac_secret="prod-hmac-secret-strong-123456789012",
            tls_ca_file=ca,
            tls_cert_file=cert,
            tls_key_file=key,
            require_mtls=True,
        )

    valid = HostAgentSettings(
        environment="production",
        control_plane_url="https://10.10.0.1:8000",
        shared_token="prod-agent-token-strong-1234567890",
        hmac_secret="prod-hmac-secret-strong-123456789012",
        tls_ca_file=ca,
        tls_cert_file=cert,
        tls_key_file=key,
        require_mtls=True,
    )
    assert valid.require_mtls is True


async def test_hmac_signing_replay_tampering_and_redis_fail_closed(tmp_path: Path) -> None:
    """Verify HMAC signatures, drift checks, body/path tampering, nonce replay, and fail-closed."""
    redis_double = InMemoryAsyncRedis()
    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="agent-bearer-secret",
        hmac_secret="agent-hmac-secret-32-chars-minimum!!",
        images_dir=tmp_path / "img",
        workspaces_dir=tmp_path / "ws",
        max_clock_skew_seconds=60,
        require_replay_protection=True,
    )
    app = create_agent_app(settings, redis_client=redis_double)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://agent.local",
        ) as client:
            # 1. Valid signed request succeeds
            nonce_1 = "nonce-valid-1"
            hdrs = _signed_headers(method="GET", path="/vms", nonce=nonce_1)
            ok = await client.get("/vms", headers=hdrs)
            assert ok.status_code == 200

            # 2. Reused nonce rejected immediately
            replay = await client.get(
                "/vms",
                headers=_signed_headers(
                    method="GET",
                    path="/vms",
                    nonce=nonce_1,
                    timestamp=hdrs["X-Request-Timestamp"],
                    signature=hdrs["X-Request-Signature"],
                ),
            )
            assert replay.status_code == 401
            assert replay.json()["error"]["code"] == "NONCE_REPLAYED"

            # 3. Concurrent replay race with identical nonce -> exactly 1 succeeds
            race_nonce = "nonce-race-1"
            race_hdrs = _signed_headers(method="GET", path="/vms", nonce=race_nonce)
            r_a, r_b = await asyncio.gather(
                client.get("/vms", headers=race_hdrs),
                client.get("/vms", headers=race_hdrs),
            )
            statuses = sorted([r_a.status_code, r_b.status_code])
            assert statuses == [200, 401]

            # 4. Invalid signature rejected
            bad_sig = await client.get(
                "/vms",
                headers=_signed_headers(
                    method="GET",
                    path="/vms",
                    signature="0" * 64,
                ),
            )
            assert bad_sig.status_code == 401
            assert bad_sig.json()["error"]["code"] == "INVALID_REQUEST_SIGNATURE"

            # 5. Modified request path after signing rejected
            path_signed = _signed_headers(method="GET", path="/vms")
            tamper_path = await client.get("/vms/fc-does-not-exist", headers=path_signed)
            assert tamper_path.status_code == 401
            assert tamper_path.json()["error"]["code"] == "INVALID_REQUEST_SIGNATURE"

            # 6. Modified request body after signing rejected
            orig_body = b'{"execution_id":"e1","command":"echo 1"}'
            body_signed = _signed_headers(
                method="POST",
                path="/vms/fc-1/executions",
                body=orig_body,
            )
            tamper_body = await client.post(
                "/vms/fc-1/executions",
                content=b'{"execution_id":"e1","command":"echo pwned"}',
                headers=body_signed,
            )
            assert tamper_body.status_code == 401
            assert tamper_body.json()["error"]["code"] == "INVALID_REQUEST_SIGNATURE"

            # 7. Stale timestamp (> 60s drift) rejected
            stale_ts = str(int(time.time()) - 120)
            stale = await client.get(
                "/vms",
                headers=_signed_headers(method="GET", path="/vms", timestamp=stale_ts),
            )
            assert stale.status_code == 401
            assert stale.json()["error"]["code"] == "REQUEST_TIMESTAMP_EXPIRED"

            # 8. Future timestamp (> 60s drift) rejected
            future_ts = str(int(time.time()) + 120)
            future = await client.get(
                "/vms",
                headers=_signed_headers(method="GET", path="/vms", timestamp=future_ts),
            )
            assert future.status_code == 401
            assert future.json()["error"]["code"] == "REQUEST_TIMESTAMP_FUTURE"

            # 9. Missing X-Request-ID rejected
            no_req_id = _signed_headers(method="GET", path="/vms", request_id=None)
            res_no_id = await client.get("/vms", headers=no_req_id)
            assert res_no_id.status_code == 400
            assert res_no_id.json()["error"]["code"] == "MISSING_REQUEST_ID"

    # 10. Redis unavailable -> fails closed with 503 REPLAY_PROTECTION_UNAVAILABLE
    down_app = create_agent_app(settings, redis_client=InMemoryAsyncRedis(fail=True))
    async with down_app.router.lifespan_context(down_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=down_app),
            base_url="http://agent.local",
        ) as client:
            down_resp = await client.get(
                "/vms",
                headers=_signed_headers(method="GET", path="/vms"),
            )
            assert down_resp.status_code == 503
            assert down_resp.json()["error"]["code"] == "REPLAY_PROTECTION_UNAVAILABLE"


def test_real_uvicorn_mtls_server_enforces_client_certificates(tmp_path: Path) -> None:
    """Real Host Agent HTTPS+mTLS server accepts valid certs and rejects missing/expired/rogue."""
    ca_key, ca_cert = _gen_ca("LightningVM Agent CA")
    rogue_key, rogue_cert = _gen_ca("Untrusted CA")

    srv_key, srv_cert = _gen_leaf(ca_key, ca_cert, "host-agent")
    cli_key, cli_cert = _gen_leaf(ca_key, ca_cert, "control-plane")
    exp_key, exp_cert = _gen_leaf(
        ca_key, ca_cert, "expired-cp", days_offset_start=-10, days_offset_end=-1
    )
    rogue_cli_key, rogue_cli_cert = _gen_leaf(rogue_key, rogue_cert, "rogue-cp")

    ca_pem = _save_pem(tmp_path / "ca.pem", ca_cert)
    srv_pem = tmp_path / "srv.pem"
    srv_key_pem = _save_pem(srv_pem, srv_cert, srv_key)
    cli_pem = tmp_path / "cli.pem"
    cli_key_pem = _save_pem(cli_pem, cli_cert, cli_key)
    exp_pem = tmp_path / "exp.pem"
    exp_key_pem = _save_pem(exp_pem, exp_cert, exp_key)
    rogue_cli_pem = tmp_path / "rogue.pem"
    rogue_cli_key_pem = _save_pem(rogue_cli_pem, rogue_cli_cert, rogue_cli_key)

    port = _free_port()
    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        bind_host="127.0.0.1",
        bind_port=port,
        shared_token="agent-bearer-secret",
        hmac_secret="agent-hmac-secret-32-chars-minimum!!",
        images_dir=tmp_path / "img",
        workspaces_dir=tmp_path / "ws",
        tls_ca_file=ca_pem,
        tls_cert_file=srv_pem,
        tls_key_file=srv_key_pem,
        require_mtls=True,
        require_replay_protection=True,
    )
    app = create_agent_app(settings, redis_client=InMemoryAsyncRedis())
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        **uvicorn_ssl_kwargs(settings),
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    valid_ctx = build_client_ssl_context(ca_file=ca_pem, cert_file=cli_pem, key_file=cli_key_pem)
    no_cert_ctx = build_client_ssl_context(ca_file=ca_pem, cert_file=None, key_file=None)
    rogue_ctx = build_client_ssl_context(
        ca_file=ca_pem, cert_file=rogue_cli_pem, key_file=rogue_cli_key_pem
    )
    exp_ctx = build_client_ssl_context(ca_file=ca_pem, cert_file=exp_pem, key_file=exp_key_pem)

    url = f"https://127.0.0.1:{port}"
    try:
        # Wait until TLS server accepts valid mTLS connection
        ready = False
        last_exc: Exception | None = None
        for _ in range(100):
            try:
                with httpx.Client(base_url=url, verify=valid_ctx, timeout=2.0) as c:
                    hdrs = _signed_headers(method="GET", path="/vms")
                    r = c.get("/vms", headers=hdrs)
                    assert r.status_code == 200
                    ready = True
                    break
            except Exception as exc:
                last_exc = exc
                time.sleep(0.05)
        assert ready, f"mTLS server did not become ready (last_exc={last_exc!r})"

        # Missing client cert fails TLS handshake
        with pytest.raises(httpx.HTTPError):
            with httpx.Client(base_url=url, verify=no_cert_ctx, timeout=2.0) as c:
                c.get("/vms", headers=_signed_headers(method="GET", path="/vms"))

        # Untrusted CA client cert fails TLS handshake
        with pytest.raises(httpx.HTTPError):
            with httpx.Client(base_url=url, verify=rogue_ctx, timeout=2.0) as c:
                c.get("/vms", headers=_signed_headers(method="GET", path="/vms"))

        # Expired client cert fails TLS handshake
        with pytest.raises(httpx.HTTPError):
            with httpx.Client(base_url=url, verify=exp_ctx, timeout=2.0) as c:
                c.get("/vms", headers=_signed_headers(method="GET", path="/vms"))
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_host_agent_durable_execution_idempotency_and_restart_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Durable SQLite store prevents duplicate execs across retries, races, and restarts."""
    ws_dir = tmp_path / "ws"
    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="agent-bearer-secret",
        hmac_secret="agent-hmac-secret-32-chars-minimum!!",
        images_dir=tmp_path / "img",
        workspaces_dir=ws_dir,
        require_replay_protection=True,
    )
    app = create_agent_app(settings, redis_client=InMemoryAsyncRedis())

    call_count = 0

    async def fake_execute_command(host_vm_id: str, **kwargs):
        nonlocal call_count
        call_count += 1
        return {
            "status": "succeeded",
            "exit_code": 0,
            "stdout": f"ran-once-{call_count}\n",
            "stderr": "",
            "duration_ms": 5,
            "truncated": False,
        }

    with TestClient(app) as client:
        monkeypatch.setattr(app.state.manager, "execute_command", fake_execute_command)
        payload = {
            "execution_id": "exec-durable-1",
            "command": "echo hi",
            "timeout_seconds": 5,
            "max_output_bytes": 4096,
        }
        raw_body = json.dumps(payload).encode("utf-8")

        # 1. First execution runs once and persists result
        r1 = client.post(
            "/vms/fc-vm-1/executions",
            content=raw_body,
            headers=_signed_headers(method="POST", path="/vms/fc-vm-1/executions", body=raw_body),
        )
        assert r1.status_code == 200
        assert r1.json()["stdout"] == "ran-once-1\n"
        assert call_count == 1

        # 2. Retried request returns cached result WITHOUT calling execute_command again
        r2 = client.post(
            "/vms/fc-vm-1/executions",
            content=raw_body,
            headers=_signed_headers(method="POST", path="/vms/fc-vm-1/executions", body=raw_body),
        )
        assert r2.status_code == 200
        assert r2.json()["stdout"] == "ran-once-1\n"
        assert call_count == 1

        # 3. Same execution_id with altered payload -> 409 EXECUTION_ID_CONFLICT
        bad_payload = json.dumps({**payload, "command": "echo evil"}).encode("utf-8")
        r_conflict = client.post(
            "/vms/fc-vm-1/executions",
            content=bad_payload,
            headers=_signed_headers(
                method="POST", path="/vms/fc-vm-1/executions", body=bad_payload
            ),
        )
        assert r_conflict.status_code == 409
        assert r_conflict.json()["error"]["code"] == "EXECUTION_ID_CONFLICT"

        # 4. Simulate an interrupted 'running' row left prior to agent crash/restart
        store: DurableExecutionStore = app.state.exec_store
        c_running = store.claim_or_get(
            execution_id="exec-crashed-midflight",
            host_vm_id="fc-vm-1",
            command="echo wait",
            timeout_seconds=5,
            max_output_bytes=4096,
        )
        assert c_running.action == "execute"
        # Same execution while still running returns 'running' status cleanly without re-executing
        running_body = json.dumps(
            {**payload, "execution_id": "exec-crashed-midflight", "command": "echo wait"}
        ).encode("utf-8")
        r_still_running = client.post(
            "/vms/fc-vm-1/executions",
            content=running_body,
            headers=_signed_headers(
                method="POST", path="/vms/fc-vm-1/executions", body=running_body
            ),
        )
        assert r_still_running.status_code == 202
        assert r_still_running.json()["status"] == "running"

    # 5. Simulate Host Agent restart: completed stays cached, interrupted becomes 409 unresolved
    restarted_app = create_agent_app(settings, redis_client=InMemoryAsyncRedis())
    with TestClient(restarted_app) as client2:
        r_after_restart = client2.post(
            "/vms/fc-vm-1/executions",
            content=raw_body,
            headers=_signed_headers(method="POST", path="/vms/fc-vm-1/executions", body=raw_body),
        )
        assert r_after_restart.status_code == 200
        assert r_after_restart.json()["stdout"] == "ran-once-1\n"

        interrupted_body = json.dumps(
            {**payload, "execution_id": "exec-crashed-midflight", "command": "echo wait"}
        ).encode("utf-8")
        r_unresolved = client2.post(
            "/vms/fc-vm-1/executions",
            content=interrupted_body,
            headers=_signed_headers(
                method="POST", path="/vms/fc-vm-1/executions", body=interrupted_body
            ),
        )
        assert r_unresolved.status_code == 409
        assert r_unresolved.json()["error"]["code"] == "EXECUTION_DUPLICATE_UNRESOLVED"


async def test_hmac_concurrent_replay_with_real_redis(tmp_path: Path) -> None:
    """Real Redis SET NX EX enforces atomic replay protection under concurrent bursts."""
    import redis.asyncio as aioredis

    redis_url = os.environ.get("LIGHTNINGVM_AGENT_REDIS_URL", "redis://127.0.0.1:6379/1")
    probe = aioredis.from_url(redis_url, decode_responses=True, socket_connect_timeout=1.5)
    try:
        await probe.ping()
    except Exception as exc:
        await probe.aclose()
        pytest.skip(f"Redis not reachable at {redis_url}: {exc}")
    await probe.aclose()

    settings = HostAgentSettings(
        enable_control_plane_sync=False,
        shared_token="agent-bearer-secret",
        hmac_secret="agent-hmac-secret-32-chars-minimum!!",
        redis_url=redis_url,
        images_dir=tmp_path / "img",
        workspaces_dir=tmp_path / "ws",
        require_replay_protection=True,
    )
    app = create_agent_app(settings)
    shared_hdrs = _signed_headers(method="GET", path="/vms")

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://agent.local",
        ) as client:
            responses = await asyncio.gather(
                *[client.get("/vms", headers=dict(shared_hdrs)) for _ in range(10)]
            )
    codes = sorted(r.status_code for r in responses)
    assert codes == [200] + [401] * 9
    assert all(
        r.json()["error"]["code"] == "NONCE_REPLAYED" for r in responses if r.status_code == 401
    )
