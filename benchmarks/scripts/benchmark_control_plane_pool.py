#!/usr/bin/env python3
"""Control Plane Prewarmed Pool vs Cold-Boot API acceptance/readiness benchmark."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import sys
import time
from pathlib import Path
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import Settings  # noqa: E402
from app.integrations.mock_runtime import MockRuntimeAdapter  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.pool.service import replenish_pool_once  # noqa: E402


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[lo]
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (rank - lo)


def _summarize(values: list[float], failures: int = 0) -> dict[str, object]:
    ordered = sorted(values)
    total = len(ordered) + failures
    avg_val = round(sum(ordered) / len(ordered), 2) if ordered else None
    fail_rate = round((failures / total) * 100.0, 2) if total > 0 else 0.0
    return {
        "sample_count": total,
        "success_count": len(ordered),
        "failure_count": failures,
        "failure_rate_pct": fail_rate,
        "concurrency": 1,
        "min_ms": round(ordered[0], 2) if ordered else None,
        "avg_ms": avg_val,
        "p50_ms": round(_percentile(ordered, 50), 2) if ordered else None,
        "p95_ms": round(_percentile(ordered, 95), 2) if ordered else None,
        "p99_ms": round(_percentile(ordered, 99), 2) if ordered else None,
        "max_ms": round(ordered[-1], 2) if ordered else None,
    }


async def run_pool_benchmark(samples: int) -> dict[str, object]:
    settings = Settings(
        environment="test",
        vm_runtime="mock",
        enable_background_workers=False,
        enable_prewarmed_pool=True,
        prewarmed_pool_size=10,
        prewarmed_pool_profile="small",
        prewarmed_pool_image="python-slim-v1",
        auth_rate_limit_per_minute=1000,
        api_rate_limit_per_minute=5000,
        default_user_max_concurrent_vms=10,
    )
    runtime = MockRuntimeAdapter(step_delay_seconds=0.0)
    app = create_app(settings=settings, runtime_adapter=runtime)

    pool_checkout_ms: list[float] = []
    cold_api_ms: list[float] = []
    cold_sched_ms: list[float] = []

    if settings.database_url.endswith("/lightningvm") and "localhost" not in settings.database_url:
        raise RuntimeError("Refusing to truncate production database")

    async with app.router.lifespan_context(app):
        session_factory = app.state.db_session_factory
        async with session_factory() as db:
            await db.execute(
                text(
                    "TRUNCATE TABLE executions, vm_events, prewarmed_vms, vms, "
                    "audit_logs, api_keys, host_heartbeats, hosts, users CASCADE"
                )
            )
            await db.commit()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            email = f"poolbench-{uuid4().hex[:8]}@example.com"
            reg = await client.post(
                "/api/v1/auth/register",
                json={"email": email, "password": "strong-password-123"},
            )
            assert reg.status_code == 201
            login = await client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "strong-password-123"},
            )
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            # Measure Prewarmed Pool checkout end-to-end across HTTP + PostgreSQL + Redis
            batch_size = 5
            batches = max(1, samples // batch_size)
            for _ in range(batches):
                await replenish_pool_once(session_factory, runtime, settings)
                created_ids: list[str] = []
                for _idx in range(batch_size):
                    t0 = time.perf_counter()
                    res = await client.post(
                        "/api/v1/vms",
                        headers={**headers, "Idempotency-Key": f"pool-{uuid4()}"},
                        json={"profile": "small", "image": "python-slim-v1"},
                    )
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    assert res.status_code == 202
                    body = res.json()
                    assert body["status"] == "ready"
                    pool_checkout_ms.append(elapsed_ms)
                    created_ids.append(body["id"])

                for vid in created_ids:
                    del_res = await client.delete(f"/api/v1/vms/{vid}", headers=headers)
                    assert del_res.status_code == 202

            # Compare with cold HTTP acceptance latency (without claiming pool)
            settings.enable_prewarmed_pool = False
            for _ in range(samples):
                t0 = time.perf_counter()
                res = await client.post(
                    "/api/v1/vms",
                    headers={**headers, "Idempotency-Key": f"cold-{uuid4()}"},
                    json={"profile": "small", "image": "python-slim-v1"},
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                assert res.status_code == 202
                cold_api_ms.append(elapsed_ms)
                if app.state.background_tasks:
                    await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)
                if app.state.background_tasks:
                    await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)
                detail_res = await client.get(f"/api/v1/vms/{res.json()['id']}", headers=headers)
                if detail_res.status_code == 200:
                    d_json = detail_res.json()
                    if d_json.get("requested_at") and d_json.get("provisioning_started_at"):
                        from datetime import datetime

                        req_t = datetime.fromisoformat(d_json["requested_at"].replace("Z", "+00:00"))
                        sched_t = datetime.fromisoformat(
                            d_json["provisioning_started_at"].replace("Z", "+00:00")
                        )
                        cold_sched_ms.append(max(0.0, (sched_t - req_t).total_seconds() * 1000.0))
                await client.delete(f"/api/v1/vms/{res.json()['id']}", headers=headers)
                if app.state.background_tasks:
                    await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)

            # Drain any pool replenish tasks before shutdown
            if app.state.background_tasks:
                await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)

    return {
        "control_plane_prewarmed_checkout_ready_ms": _summarize(pool_checkout_ms),
        "control_plane_cold_accept_only_ms": _summarize(cold_api_ms),
        "control_plane_scheduling_ms": _summarize(cold_sched_ms),
    }


def main() -> int:
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description="Benchmark Control Plane prewarmed pool")
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()
    result = asyncio.run(run_pool_benchmark(args.samples))
    out = json.dumps(result, indent=2)
    print(out)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(out + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
