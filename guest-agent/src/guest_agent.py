#!/usr/bin/env python3
"""Minimal guest readiness and bounded command execution daemon over AF_VSOCK."""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass

VSOCK_PORT = int(os.environ.get("LIGHTNINGVM_GUEST_VSOCK_PORT", "5050"))
AGENT_VERSION = "0.2.0"
MAX_LINE_BYTES = 24576
DEFAULT_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 300
DEFAULT_MAX_OUTPUT_BYTES = 65536

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [guest-agent] %(message)s",
)
logger = logging.getLogger("guest_agent")

_RUNNING = True
_EXEC_LOCK = threading.Lock()


@dataclass
class _ActiveExecution:
    process: subprocess.Popen[bytes]
    cancelled: bool = False


_ACTIVE_EXECUTIONS: dict[str, _ActiveExecution] = {}


def _handle_signal(signum: int, _frame: object) -> None:
    global _RUNNING
    logger.info("received signal %s, shutting down", signum)
    _RUNNING = False


def _read_bounded_line(
    conn: socket.socket, limit: int = MAX_LINE_BYTES
) -> tuple[bytes | None, bool]:
    chunks: list[bytes] = []
    total = 0
    while total < limit:
        chunk = conn.recv(min(2048, limit - total))
        if not chunk:
            break
        newline_idx = chunk.find(b"\n")
        if newline_idx != -1:
            chunks.append(chunk[: newline_idx + 1])
            return b"".join(chunks), False
        chunks.append(chunk)
        total += len(chunk)
    if total >= limit:
        return b"".join(chunks), True
    return (b"".join(chunks) if chunks else None), False


def _read_stream_bounded(stream: object, limit: int, result_slot: list[object]) -> None:
    """Read stream up to limit bytes, draining remainder so child cannot deadlock."""
    collected = bytearray()
    truncated = False
    try:
        while True:
            chunk = stream.read(4096)  # type: ignore[attr-defined]
            if not chunk:
                break
            remaining = limit - len(collected)
            if remaining > 0:
                collected.extend(chunk[:remaining])
            if len(chunk) > remaining:
                truncated = True
    except Exception:
        pass
    finally:
        try:
            stream.close()  # type: ignore[attr-defined]
        except Exception:
            pass
    result_slot[0] = bytes(collected).decode("utf-8", errors="replace")
    result_slot[1] = truncated


def _kill_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _execute_command(request: dict[str, object]) -> dict[str, object]:
    execution_id = str(request.get("execution_id") or "").strip()
    command = request.get("command")
    if not execution_id or not isinstance(command, str) or not command:
        return {"status": "error", "code": "INVALID_REQUEST", "message": "Invalid exec request"}

    try:
        timeout_seconds = float(request.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        return {"status": "error", "code": "INVALID_TIMEOUT", "message": "Invalid timeout"}
    if timeout_seconds <= 0 or timeout_seconds > MAX_TIMEOUT_SECONDS:
        return {"status": "error", "code": "INVALID_TIMEOUT", "message": "Timeout out of bounds"}

    try:
        max_output_bytes = int(request.get("max_output_bytes", DEFAULT_MAX_OUTPUT_BYTES))
    except (TypeError, ValueError):
        max_output_bytes = DEFAULT_MAX_OUTPUT_BYTES
    max_output_bytes = max(256, min(max_output_bytes, 262144))

    started = time.perf_counter()
    timed_out = False

    with tempfile.TemporaryDirectory(prefix="lvm-exec-", dir="/tmp") as workdir:
        safe_env = {
            "PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": workdir,
            "TMPDIR": workdir,
            "LANG": "C.UTF-8",
        }
        proc = subprocess.Popen(
            ["/bin/sh", "-c", command],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            cwd=workdir,
            env=safe_env,
            start_new_session=True,
        )

        active = _ActiveExecution(process=proc)
        with _EXEC_LOCK:
            _ACTIVE_EXECUTIONS[execution_id] = active

        stdout_slot: list[object] = ["", False]
        stderr_slot: list[object] = ["", False]
        t_out = threading.Thread(
            target=_read_stream_bounded,
            args=(proc.stdout, max_output_bytes, stdout_slot),
            daemon=True,
        )
        t_err = threading.Thread(
            target=_read_stream_bounded,
            args=(proc.stderr, max_output_bytes, stderr_slot),
            daemon=True,
        )
        t_out.start()
        t_err.start()

        try:
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_group(proc.pid)
            proc.wait(timeout=2.0)
        finally:
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            with _EXEC_LOCK:
                _ACTIVE_EXECUTIONS.pop(execution_id, None)

    duration_ms = max(0, int((time.perf_counter() - started) * 1000))
    stdout_text = str(stdout_slot[0])
    stderr_text = str(stderr_slot[0])
    truncated = bool(stdout_slot[1] or stderr_slot[1])

    if active.cancelled:
        exec_status = "cancelled"
        exit_code = None
    elif timed_out:
        exec_status = "timed_out"
        exit_code = None
    elif proc.returncode == 0:
        exec_status = "succeeded"
        exit_code = 0
    else:
        exec_status = "failed"
        exit_code = proc.returncode

    return {
        "status": exec_status,
        "exit_code": exit_code,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "duration_ms": duration_ms,
        "truncated": truncated,
    }


def _cancel_execution(request: dict[str, object]) -> dict[str, object]:
    execution_id = str(request.get("execution_id") or "").strip()
    if not execution_id:
        return {"status": "error", "code": "INVALID_REQUEST", "message": "Missing execution_id"}

    with _EXEC_LOCK:
        active = _ACTIVE_EXECUTIONS.get(execution_id)
        if active is not None:
            active.cancelled = True
            pid = active.process.pid
        else:
            pid = None

    if pid is not None:
        _kill_process_group(pid)
        return {"status": "cancelled", "found": True}
    return {"status": "not_found", "found": False}


def _handle_connection(conn: socket.socket) -> None:
    conn.settimeout(310.0)
    try:
        raw, too_large = _read_bounded_line(conn)
        if raw is None:
            return
        if too_large:
            response: dict[str, object] = {"status": "error", "code": "REQUEST_TOO_LARGE"}
        else:
            try:
                request = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                response = {"status": "error", "code": "INVALID_JSON"}
            else:
                req_type = request.get("type")
                if req_type == "ping":
                    response = {"status": "ready", "agent_version": AGENT_VERSION}
                elif req_type == "exec":
                    response = _execute_command(request)
                elif req_type == "cancel":
                    response = _cancel_execution(request)
                else:
                    response = {"status": "error", "code": "UNSUPPORTED_OPERATION"}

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
    srv.listen(32)
    srv.settimeout(1.0)
    logger.info("listening on vsock port %d (agent %s)", VSOCK_PORT, AGENT_VERSION)

    try:
        while _RUNNING:
            try:
                conn, _addr = srv.accept()
            except TimeoutError:
                continue
            threading.Thread(target=_handle_connection, args=(conn,), daemon=True).start()
    finally:
        srv.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
