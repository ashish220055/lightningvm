"""Pytest fixtures for Milestone 1 integration and unit tests."""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings, get_settings
from app.main import create_app


@pytest.fixture
def test_settings() -> Settings:
    """Return Settings initialized from environment/.env for testing."""
    get_settings.cache_clear()
    return get_settings()


@pytest.fixture
async def client(test_settings: Settings) -> AsyncIterator[AsyncClient]:
    """Yield an AsyncClient with FastAPI lifespan startup and shutdown executed."""
    application = create_app(test_settings)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
