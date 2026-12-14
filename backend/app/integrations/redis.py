"""Async Redis client integration and health probe."""

import asyncio
import logging

from redis.asyncio import Redis

logger = logging.getLogger(__name__)


def create_redis_client(redis_url: str) -> Redis:
    """Create a configured async Redis client."""
    return Redis.from_url(
        redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=2.0,
        socket_timeout=2.0,
    )


async def check_redis_health(client: Redis | None, timeout_seconds: float = 2.0) -> bool:
    """Ping Redis within the bounded timeout without exposing credentials."""
    if client is None:
        return False
    try:
        result = await asyncio.wait_for(client.ping(), timeout=timeout_seconds)
        return bool(result)
    except Exception as exc:
        logger.warning(
            "redis_health_check_failed",
            extra={"error_type": type(exc).__name__},
        )
        return False
