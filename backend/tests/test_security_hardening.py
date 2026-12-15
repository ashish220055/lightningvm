"""Security hardening tests for secrets validation, path injection, leakage, and isolation."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.main import create_app


def _register_and_login(client: TestClient, email: str) -> dict[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "strong-password-123"},
    )
    assert reg.status_code == 201
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "strong-password-123"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_production_environment_rejects_default_placeholder_secrets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Production settings validator blocks weak secrets, HTTP URLs, and missing mTLS certs."""
    for env_key in (
        "JWT_SECRET_KEY",
        "API_KEY_PEPPER",
        "HOST_AGENT_SHARED_TOKEN",
        "HOST_ADMIN_TOKEN",
        "HOST_AGENT_HMAC_SECRET",
    ):
        monkeypatch.delenv(env_key, raising=False)

    ca_file = tmp_path / "ca.pem"
    cert_file = tmp_path / "client.pem"
    key_file = tmp_path / "client.key"
    for p in (ca_file, cert_file, key_file):
        p.write_text("dummy", encoding="utf-8")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production")

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            jwt_secret_key="ci-test-jwt-secret-key-placeholder-32-chars",
            api_key_pepper="ci-test-api-key-pepper-placeholder",
            host_agent_shared_token="ci-test-host-agent-token-placeholder",
        )

    # HTTP agent URL rejected in production even with valid secrets and TLS files
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            jwt_secret_key="prod-only-very-strong-random-jwt-signing-secret-value-12345",
            api_key_pepper="prod-only-strong-random-pepper-123456",
            host_agent_shared_token="prod-only-strong-host-agent-token-123456",
            host_admin_token="prod-only-strong-host-admin-token-123456",
            host_agent_hmac_secret="prod-only-strong-hmac-signing-secret-key-12345",
            host_agent_url="http://10.10.0.2:8090",
            host_agent_tls_ca_file=ca_file,
            host_agent_tls_cert_file=cert_file,
            host_agent_tls_key_file=key_file,
        )

    valid_prod = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key="prod-only-very-strong-random-jwt-signing-secret-value-12345",
        api_key_pepper="prod-only-strong-random-pepper-123456",
        host_agent_shared_token="prod-only-strong-host-agent-token-123456",
        host_admin_token="prod-only-strong-host-admin-token-123456",
        host_agent_hmac_secret="prod-only-strong-hmac-signing-secret-key-12345",
        host_agent_url="https://10.10.0.2:8090",
        host_agent_tls_ca_file=ca_file,
        host_agent_tls_cert_file=cert_file,
        host_agent_tls_key_file=key_file,
    )
    assert valid_prod.environment == "production"


def test_path_injection_and_secret_non_leakage_and_cross_user_isolation(
    clean_state: None,
) -> None:
    """Verify allowlist blocks path traversal, endpoints hide secrets, and ownership holds."""
    settings = Settings(
        environment="test",
        vm_runtime="mock",
        enable_background_workers=False,
        auth_rate_limit_per_minute=100,
        api_rate_limit_per_minute=500,
        jwt_secret_key="super-secret-jwt-test-value-do-not-leak-in-responses",
        api_key_pepper="super-secret-pepper-do-not-leak",
        host_agent_shared_token="super-secret-host-token-do-not-leak",
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.0)
    app = create_app(settings=settings, runtime_adapter=runtime)

    with TestClient(app) as client:
        headers_a = _register_and_login(client, "sec-a@example.com")
        headers_b = _register_and_login(client, "sec-b@example.com")

        # 1. Path injection on profile/image blocked by DB allowlists
        bad_profile = client.post(
            "/api/v1/vms",
            headers={**headers_a, "Idempotency-Key": "sec-bad-profile"},
            json={"profile": "../../etc/passwd", "image": "python-slim-v1"},
        )
        assert bad_profile.status_code in (400, 404, 422)

        bad_image = client.post(
            "/api/v1/vms",
            headers={**headers_a, "Idempotency-Key": "sec-bad-image"},
            json={"profile": "small", "image": "/var/lib/firecracker/evil.ext4"},
        )
        assert bad_image.status_code in (400, 404, 422)

        # 2. Internal host routes reject user JWTs
        internal_attempt = client.get("/internal/hosts", headers=headers_a)
        assert internal_attempt.status_code in (401, 403)

        # 3. Cross-user API key & VM isolation
        key_res = client.post("/api/v1/api-keys", headers=headers_a, json={"name": "sec-key"})
        assert key_res.status_code == 201
        raw_api_key = key_res.json()["api_key"]
        key_id = key_res.json()["id"]

        cross_revoke = client.delete(f"/api/v1/api-keys/{key_id}", headers=headers_b)
        assert cross_revoke.status_code == 403

        # 4. Secrets never leaked in API key list, health, or Prometheus metrics
        list_keys = client.get("/api/v1/api-keys", headers=headers_a)
        assert list_keys.status_code == 200
        assert raw_api_key not in list_keys.text

        metrics_res = client.get("/metrics")
        assert metrics_res.status_code == 200
        ready_res = client.get("/health/ready")
        assert ready_res.status_code == 200

        for response_text in (metrics_res.text, ready_res.text, bad_image.text):
            assert "super-secret" not in response_text
            assert raw_api_key not in response_text
            assert "postgresql+asyncpg" not in response_text
            assert "change-me-local-dev-only" not in response_text
