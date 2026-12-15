"""Durable SQLite WAL ledger for Host Agent execution idempotency and crash recovery."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


def execution_payload_hash(
    *,
    host_vm_id: str,
    command: str,
    timeout_seconds: int,
    max_output_bytes: int,
) -> str:
    """Compute stable SHA-256 fingerprint of execution parameters."""
    canonical = json.dumps(
        {
            "host_vm_id": host_vm_id,
            "command": command,
            "timeout_seconds": timeout_seconds,
            "max_output_bytes": max_output_bytes,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True, slots=True)
class ClaimDecision:
    """Result of atomic execution claim/dedup lookup."""

    action: Literal["execute", "completed", "running", "conflict", "unresolved"]
    cached_result: dict[str, object] | None = None


class DurableExecutionStore:
    """SQLite-backed durable execution store surviving Host Agent crashes/restarts."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_executions (
                    execution_id TEXT PRIMARY KEY,
                    host_vm_id TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )

    def mark_interrupted_on_startup(self) -> int:
        """Mark any execution left 'running' prior to crash/restart as unresolved."""
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "UPDATE agent_executions SET status = 'unresolved', updated_at = ? "
                "WHERE status = 'running'",
                (now,),
            )
            conn.execute("COMMIT")
            return int(cur.rowcount)

    def claim_or_get(
        self,
        *,
        execution_id: str,
        host_vm_id: str,
        command: str,
        timeout_seconds: int,
        max_output_bytes: int,
    ) -> ClaimDecision:
        """Atomically claim a new execution or resolve duplicate/replayed attempts."""
        p_hash = execution_payload_hash(
            host_vm_id=host_vm_id,
            command=command,
            timeout_seconds=timeout_seconds,
            max_output_bytes=max_output_bytes,
        )
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT payload_hash, status, result_json FROM agent_executions "
                    "WHERE execution_id = ?",
                    (execution_id,),
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO agent_executions "
                        "(execution_id, host_vm_id, payload_hash, status, result_json, "
                        "created_at, updated_at) VALUES (?, ?, ?, 'running', NULL, ?, ?)",
                        (execution_id, host_vm_id, p_hash, now, now),
                    )
                    conn.execute("COMMIT")
                    return ClaimDecision(action="execute")

                existing_hash, status, result_json = row
                conn.execute("COMMIT")
                if existing_hash != p_hash:
                    return ClaimDecision(action="conflict")
                if status == "completed" and result_json:
                    return ClaimDecision(action="completed", cached_result=json.loads(result_json))
                if status == "running":
                    return ClaimDecision(action="running")
                return ClaimDecision(action="unresolved")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def mark_completed(self, *, execution_id: str, result: dict[str, object]) -> None:
        """Persist completed execution payload durably."""
        now = time.time()
        serialized = json.dumps(result, separators=(",", ":"))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE agent_executions SET status = 'completed', result_json = ?, updated_at = ? "
                "WHERE execution_id = ?",
                (serialized, now, execution_id),
            )
            conn.execute("COMMIT")

    def mark_unresolved(self, *, execution_id: str) -> None:
        """Mark an errored execution unresolved so duplicate retries fail consistently."""
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE agent_executions SET status = 'unresolved', updated_at = ? "
                "WHERE execution_id = ? AND status = 'running'",
                (now, execution_id),
            )
            conn.execute("COMMIT")
