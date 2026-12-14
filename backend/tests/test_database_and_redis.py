"""Tests for PostgreSQL connectivity, Redis connectivity, and Alembic migrations."""

import subprocess
import sys
from pathlib import Path

from sqlalchemy import text

from app.core.config import Settings
from app.db.session import create_engine_and_sessionmaker
from app.integrations.redis import create_redis_client

BACKEND_DIR = Path(__file__).resolve().parents[1]

EXPECTED_TABLES = {
    "users",
    "api_keys",
    "vm_profiles",
    "vm_images",
    "hosts",
    "vms",
    "executions",
    "host_heartbeats",
    "vm_events",
    "audit_logs",
}


async def test_postgres_connection_and_schema_tables(test_settings: Settings) -> None:
    """Verify PostgreSQL connection and presence of all 10 tables from database_design.md."""
    engine, _ = create_engine_and_sessionmaker(test_settings)
    try:
        async with engine.connect() as conn:
            val = await conn.scalar(text("SELECT 1"))
            assert val == 1

            result = await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
                )
            )
            tables = {row[0] for row in result.fetchall()}
            assert EXPECTED_TABLES.issubset(tables)
    finally:
        await engine.dispose()


async def test_redis_connection_ping_and_roundtrip(test_settings: Settings) -> None:
    """Verify Redis connection and ephemeral key write/read/delete."""
    redis_client = create_redis_client(test_settings.redis_url)
    test_key = "lightningvm:test:m1_ping"
    try:
        assert await redis_client.ping() is True
        await redis_client.set(test_key, "ok", ex=10)
        assert await redis_client.get(test_key) == "ok"
        await redis_client.delete(test_key)
    finally:
        await redis_client.aclose()


def test_alembic_upgrade_downgrade_upgrade_cycle() -> None:
    """Verify migrations cleanly downgrade to base, upgrade to head, and match models."""
    alembic_cmd = [sys.executable, "-m", "alembic"]

    for args in (["downgrade", "base"], ["upgrade", "head"], ["check"]):
        proc = subprocess.run(
            [*alembic_cmd, *args],
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (
            f"alembic {' '.join(args)} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
