#!/usr/bin/env python3
"""Operator CLI for issuing, rotating, and revoking per-host Host Agent credentials."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.db.session import create_engine_and_sessionmaker  # noqa: E402
from app.modules.hosts.schemas import (  # noqa: E402
    IssueBootstrapCredentialRequest,
    IssueHostCredentialRequest,
)
from app.modules.hosts.service import (  # noqa: E402
    issue_bootstrap_credential,
    issue_host_credential,
    revoke_host_credential,
)


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine, session_factory = create_engine_and_sessionmaker(settings)
    try:
        async with session_factory() as db:
            if args.command == "bootstrap":
                res = await issue_bootstrap_credential(
                    db,
                    payload=IssueBootstrapCredentialRequest(
                        agent_identity=args.agent_identity,
                        expires_in_minutes=args.expires_in_minutes,
                    ),
                    settings=settings,
                    source_ip="cli",
                )
                print(
                    f"Bootstrap credential issued id={res.id} agent_identity={res.agent_identity} "
                    f"expires_at={res.expires_at}"
                )
                print(f"TOKEN (shown once): {res.token}")
            elif args.command == "rotate":
                res = await issue_host_credential(
                    db,
                    host_id=UUID(args.host_id),
                    payload=IssueHostCredentialRequest(expires_in_days=args.expires_in_days),
                    settings=settings,
                    source_ip="cli",
                    rotate_existing=True,
                )
                print(
                    f"Host credential rotated id={res.id} host_id={res.host_id} "
                    f"expires_at={res.expires_at}"
                )
                print(f"TOKEN (shown once): {res.token}")
            elif args.command == "revoke":
                await revoke_host_credential(
                    db,
                    host_id=UUID(args.host_id),
                    credential_id=UUID(args.credential_id),
                    source_ip="cli",
                )
                print(f"Revoked credential {args.credential_id} for host {args.host_id}")
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage LightningVM per-host agent credentials")
    sub = parser.add_subparsers(dest="command", required=True)

    p_boot = sub.add_parser(
        "bootstrap", help="Issue one-time bootstrap token for an agent identity"
    )
    p_boot.add_argument("--agent-identity", required=True)
    p_boot.add_argument("--expires-in-minutes", type=int, default=60)

    p_rot = sub.add_parser("rotate", help="Rotate active agent credential for a registered host")
    p_rot.add_argument("--host-id", required=True)
    p_rot.add_argument("--expires-in-days", type=int, default=90)

    p_rev = sub.add_parser("revoke", help="Revoke a host credential immediately")
    p_rev.add_argument("--host-id", required=True)
    p_rev.add_argument("--credential-id", required=True)

    args = parser.parse_args()
    asyncio.run(_run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
