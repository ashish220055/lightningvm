"""Pytest fixtures for LightningVM integration and unit tests."""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.config import Settings, get_settings
from app.db.session import create_engine_and_sessionmaker
from app.integrations.mock_runtime import MockRuntimeAdapter
from app.integrations.redis import create_redis_client
from app.main import create_app


@pytest.fixture
def test_settings() -> Settings:
    """Return Settings initialized from environment/.env for testing."""
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def clean_state(test_settings: Settings) -> AsyncIterator[None]:
    """Reset transactional PostgreSQL tables and Redis keys while keeping seeded catalog rows."""
    engine, _ = create_engine_and_sessionmaker(test_settings)
    redis_client = create_redis_client(test_settings.redis_url)

    async def _cleanup() -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE audit_logs, vm_events, host_heartbeats, executions, "
                    "vms, hosts, api_keys, users CASCADE"
                )
            )
            await conn.execute(
                text("DELETE FROM vm_profiles WHERE name NOT IN ('small', 'medium')")
            )
            await conn.execute(text("DELETE FROM vm_images WHERE name != 'python-slim-v1'"))
        keys = [key async for key in redis_client.scan_iter("lightningvm:*")]
        if keys:
            await redis_client.delete(*keys)

    await _cleanup()
    try:
        yield
    finally:
        await _cleanup()
        await redis_client.aclose()
        await engine.dispose()


@pytest.fixture
def mock_runtime() -> MockRuntimeAdapter:
    """Return a fast MockRuntimeAdapter instance for lifecycle tests."""
    return MockRuntimeAdapter(step_delay_seconds=0.005)


@pytest.fixture
async def client(
    test_settings: Settings,
    mock_runtime: MockRuntimeAdapter,
) -> AsyncIterator[AsyncClient]:
    """Yield an AsyncClient with FastAPI lifespan startup and shutdown executed."""
    application = create_app(test_settings, runtime_adapter=mock_runtime)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
