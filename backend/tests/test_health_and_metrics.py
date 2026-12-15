"""Tests for app startup, health probes, Prometheus metrics, error envelope, and redaction."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.logging import redact_string, sanitize_log_data
from app.main import create_app


async def test_health_live_returns_200_without_dependencies() -> None:
    """GET /health/live succeeds even when DB/Redis engines are absent or unreachable."""
    broken_settings = Settings(
        database_url="postgresql+asyncpg://baduser:supersecret@127.0.0.1:59999/none",
        redis_url="redis://127.0.0.1:59998/0",
        readiness_check_timeout_seconds=0.2,
    )
    app = create_app(broken_settings)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        resp = await ac.get("/health/live")

    assert resp.status_code == 200
    assert resp.json() == {"status": "alive"}
    assert "X-Request-ID" in resp.headers


async def test_health_ready_returns_200_when_postgres_and_redis_are_healthy(
    client: AsyncClient,
) -> None:
    """GET /health/ready returns 200 when both PostgreSQL and Redis respond."""
    resp = await client.get("/health/ready")

    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ready",
        "checks": {"database": "ok", "redis": "ok"},
    }


@pytest.mark.parametrize(
    ("bad_db", "bad_redis", "expected_checks"),
    [
        (True, False, {"database": "unavailable", "redis": "ok"}),
        (False, True, {"database": "ok", "redis": "unavailable"}),
        (True, True, {"database": "unavailable", "redis": "unavailable"}),
    ],
)
async def test_health_ready_returns_503_when_dependency_fails_without_leaking_secrets(
    test_settings: Settings,
    bad_db: bool,
    bad_redis: bool,
    expected_checks: dict[str, str],
) -> None:
    """GET /health/ready returns 503 and sanitized checks if DB or Redis fails."""
    secret_pw = "super-secret-db-pass-123"
    custom_settings = Settings(
        database_url=(
            f"postgresql+asyncpg://baduser:{secret_pw}@127.0.0.1:59999/nodb"
            if bad_db
            else test_settings.database_url
        ),
        redis_url="redis://127.0.0.1:59998/0" if bad_redis else test_settings.redis_url,
        readiness_check_timeout_seconds=0.3,
    )
    app: FastAPI = create_app(custom_settings)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            resp = await ac.get("/health/ready")

    assert resp.status_code == 503
    assert resp.json() == {"status": "not_ready", "checks": expected_checks}
    assert secret_pw not in resp.text
    assert "127.0.0.1" not in resp.text
    assert "postgresql" not in resp.text.lower()


async def test_metrics_endpoint_exposes_prometheus_format_without_secrets(
    client: AsyncClient,
) -> None:
    """GET /metrics is unauthenticated and returns Prometheus metrics without secrets."""
    await client.get("/health/live")
    await client.get("/health/ready")
    resp = await client.get("/metrics")

    assert resp.status_code == 200
    assert "text/plain" in resp.headers["content-type"]
    body = resp.text
    assert "lightningvm_http_requests_total" in body
    assert "lightningvm_http_request_duration_seconds" in body
    assert "lightningvm_control_plane_info" in body
    assert 'lightningvm_dependency_healthy{dependency="postgres"} 1.0' in body
    assert 'lightningvm_dependency_healthy{dependency="redis"} 1.0' in body
    assert "lightningvm_host_vcpu_total" in body
    assert "change-me-local-dev-only" not in body
    assert "jwt_secret" not in body.lower()


async def test_error_envelope_for_unknown_route(client: AsyncClient) -> None:
    """404 responses conform to the standard error envelope."""
    resp = await client.get("/api/v1/does-not-exist")

    assert resp.status_code == 404
    body = resp.json()
    assert set(body.keys()) == {"error"}
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["error"]["request_id"] == resp.headers["X-Request-ID"]


def test_logging_redacts_secrets_and_url_credentials() -> None:
    """Log helpers mask passwords, bearer tokens, and secret fields."""
    raw_url = "postgresql+asyncpg://lightningvm:my-secret-pw@localhost:5432/lightningvm"
    assert "my-secret-pw" not in redact_string(raw_url)
    assert "[REDACTED]" in redact_string(raw_url)

    bearer = "Authorization: Bearer lvm_secret_token_value"
    assert "lvm_secret_token_value" not in redact_string(bearer)

    sanitized = sanitize_log_data(
        {
            "password": "abc",
            "jwt_secret_key": "xyz",
            "database_url": raw_url,
            "method": "GET",
        }
    )
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["jwt_secret_key"] == "[REDACTED]"
    assert "my-secret-pw" not in sanitized["database_url"]
    assert sanitized["method"] == "GET"
