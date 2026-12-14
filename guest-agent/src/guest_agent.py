#!/usr/bin/env python3
"""Minimal guest readiness agent listening over AF_VSOCK inside Firecracker microVMs."""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import sys

VSOCK_PORT = int(os.environ.get("LIGHTNINGVM_GUEST_VSOCK_PORT", "5050"))
AGENT_VERSION = "0.1.0"
MAX_LINE_BYTES = 4096

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [guest-agent] %(message)s",
)
logger = logging.getLogger("guest_agent")

_RUNNING = True


def _handle_signal(signum: int, _frame: object) -> None:
    global _RUNNING
    logger.info("received signal %s, shutting down", signum)
    _RUNNING = False


def _read_bounded_line(conn: socket.socket, limit: int = MAX_LINE_BYTES) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        chunk = conn.recv(min(1024, limit - total))
        if not chunk:
            break
        newline_idx = chunk.find(b"\n")
        if newline_idx != -1:
            chunks.append(chunk[: newline_idx + 1])
            return b"".join(chunks)
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks) if chunks else None


def _handle_connection(conn: socket.socket) -> None:
    conn.settimeout(5.0)
    try:
        raw = _read_bounded_line(conn)
        if not raw:
            return
        if len(raw) >= MAX_LINE_BYTES and not raw.endswith(b"\n"):
            response = {"status": "error", "code": "REQUEST_TOO_LARGE"}
        else:
            try:
                request = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                response = {"status": "error", "code": "INVALID_JSON"}
            else:
                req_type = request.get("type")
                if req_type == "ping":
                    response = {
                        "status": "ready",
                        "agent_version": AGENT_VERSION,
                    }
                else:
                    response = {
                        "status": "error",
                        "code": "UNSUPPORTED_OPERATION",
                    }
        conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
    except Exception as exc:
        logger.warning("connection error: %s", type(exc).__name__)
    finally:
        conn.close()


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if not hasattr(socket, "AF_VSOCK"):
        logger.error("AF_VSOCK is not supported in this Python/kernel environment")
        return 1

    srv = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((socket.VMADDR_CID_ANY, VSOCK_PORT))
    srv.listen(16)
    srv.settimeout(1.0)
    logger.info("listening on vsock port %d", VSOCK_PORT)

    try:
        while _RUNNING:
            try:
                conn, _addr = srv.accept()
            except TimeoutError:
                continue
            _handle_connection(conn)
    finally:
        srv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
