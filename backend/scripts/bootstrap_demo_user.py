#!/usr/bin/env python3
"""Create or update a restricted public demo user account with low quotas."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.db.models.user import User  # noqa: E402
from app.db.session import create_engine_and_sessionmaker  # noqa: E402


async def upsert_demo_user(email: str, password: str) -> None:
    settings = get_settings()
    engine, session_factory = create_engine_and_sessionmaker(settings)
    normalized = email.strip().lower()
    try:
        async with session_factory() as db:
            existing = await db.scalar(select(User).where(User.email == normalized))
            if existing is not None:
                existing.password_hash = hash_password(password)
                existing.status = "active"
                action = "updated"
            else:
                db.add(
                    User(
                        email=normalized,
                        password_hash=hash_password(password),
                        role="user",
                        status="active",
                    )
                )
                action = "created"
            await db.commit()
        print(f"Demo user {action}: {normalized}")
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap restricted LightningVM demo user")
    parser.add_argument(
        "--email", default=os.environ.get("DEMO_USER_EMAIL", "demo@lightningvm.dev")
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("DEMO_USER_PASSWORD", ""),
        help="Password (min 12 chars); prefers DEMO_USER_PASSWORD env var",
    )
    args = parser.parse_args()
    if len(args.password) < 12:
        raise SystemExit("Provide a password of at least 12 characters via --password or env")
    asyncio.run(upsert_demo_user(args.email, args.password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
