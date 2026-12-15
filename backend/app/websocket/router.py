"""Authenticated WebSocket router streaming live VM lifecycle updates."""

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status

from app.core.config import Settings, get_settings
from app.core.dependencies import access_blocklist_key
from app.core.exceptions import AppError
from app.core.security import decode_token
from app.db.models.user import User
from app.websocket.pubsub import vm_events_channel

logger = logging.getLogger(__name__)

router = APIRouter(tags=["websocket"])


async def _authenticate_ws(websocket: WebSocket, token: str | None) -> User | None:
    raw_token = (token or "").strip()
    if not raw_token:
        auth_header = websocket.headers.get("Authorization", "")
        if auth_header.lower().startswith("bearer "):
            raw_token = auth_header[7:].strip()

    if not raw_token:
        return None

    settings: Settings = getattr(websocket.app.state, "settings", None) or get_settings()
    try:
        payload = decode_token(raw_token, expected_type="access", settings=settings)
    except AppError:
        return None

    redis = websocket.app.state.redis
    try:
        if await redis.exists(access_blocklist_key(payload.jti)):
            return None
    except Exception:
        return None

    session_factory = websocket.app.state.db_session_factory
    async with session_factory() as db:
        user = await db.get(User, payload.sub)
        if user is None or user.status != "active":
            return None
        return user


@router.websocket("/ws/vms")
async def vm_lifecycle_websocket(
    websocket: WebSocket,
    token: str | None = Query(default=None),
) -> None:
    """Stream real-time VM lifecycle events for the authenticated caller."""
    user = await _authenticate_ws(websocket, token)
    if user is None:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Unauthorized")
        return

    await websocket.accept()
    await websocket.send_text(json.dumps({"type": "connected", "user_id": str(user.id)}))

    redis = websocket.app.state.redis
    pubsub = redis.pubsub()
    channel = vm_events_channel(user.id)
    await pubsub.subscribe(channel)

    async def _forward_pubsub() -> None:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message is not None and message.get("type") == "message":
                data = message.get("data")
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                if isinstance(data, str):
                    await websocket.send_text(data)
            else:
                await asyncio.sleep(0.05)

    async def _listen_client() -> None:
        while True:
            text_msg = await websocket.receive_text()
            if text_msg.strip().lower() == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))

    forward_task = asyncio.create_task(_forward_pubsub())
    receive_task = asyncio.create_task(_listen_client())
    try:
        done, pending = await asyncio.wait(
            {forward_task, receive_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(
                exc, (WebSocketDisconnect, asyncio.CancelledError)
            ):
                logger.warning("ws_stream_error", extra={"error_type": type(exc).__name__})
    except WebSocketDisconnect:
        pass
    finally:
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe(channel)
            await pubsub.aclose()
