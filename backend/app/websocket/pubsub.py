"""Redis pub/sub helper for publishing user-scoped VM lifecycle events."""

import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis

logger = logging.getLogger(__name__)


def vm_events_channel(user_id: UUID) -> str:
    """Return the user-scoped Redis pub/sub channel name for VM lifecycle events."""
    return f"lightningvm:vm_events:{user_id}"


async def publish_vm_event(
    redis: Redis | None,
    *,
    user_id: UUID,
    vm_id: UUID,
    status: str,
    from_status: str | None,
    event_type: str,
    runtime_mode: str,
    is_simulated: bool,
) -> None:
    """Publish a sanitized VM lifecycle event to the owning user's Redis channel."""
    if redis is None:
        return
    payload = {
        "type": "vm.status_changed",
        "vm_id": str(vm_id),
        "status": status,
        "from_status": from_status,
        "event_type": event_type,
        "runtime_mode": runtime_mode,
        "is_simulated": is_simulated,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    try:
        await redis.publish(vm_events_channel(user_id), json.dumps(payload))
    except Exception as exc:
        logger.warning(
            "websocket_pubsub_publish_failed",
            extra={"vm_id": str(vm_id), "error_type": type(exc).__name__},
        )
