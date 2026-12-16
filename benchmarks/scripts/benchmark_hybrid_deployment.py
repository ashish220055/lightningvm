#!/usr/bin/env python3
"""End-to-end live hybrid deployment benchmark against the public HTTPS Control Plane.

Measures API 202 acceptance, control-plane scheduling, actual guest-ready provisioning,
client wall-clock boot, bounded Python execution over AF_VSOCK, and teardown over
WebSockets without polling rate-limit noise.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import secrets
import time
from datetime import datetime
from pathlib import Path

import httpx
import websockets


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


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


async def _wait_vm_status(
    ws: websockets.ClientConnection,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    vm_id: str,
    targets: tuple[str, ...],
    timeout_s: float = 25.0,
) -> str:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        remaining = max(0.2, deadline - time.monotonic())
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=min(remaining, 3.0))
            msg = json.loads(raw)
            if msg.get("vm_id") == vm_id and msg.get("status") in targets:
                return str(msg["status"])
        except TimeoutError:
            resp = await client.get(f"/api/v1/vms/{vm_id}", headers=headers)
            if resp.status_code == 200 and resp.json().get("status") in targets:
                return str(resp.json()["status"])
    return "timeout"


async def run_hybrid_benchmark(base_url: str, samples: int, profile: str, image: str) -> dict[str, object]:
    email = f"v1-bench-{secrets.token_hex(4)}@example.com"
    pwd = f"BenchPass-{secrets.token_urlsafe(12)}!"
    ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")

    api_accept_ms: list[float] = []
    scheduling_ms: list[float] = []
    server_ready_ms: list[float] = []
    client_ready_ms: list[float] = []
    exec_e2e_ms: list[float] = []
    guest_exec_ms: list[float] = []
    boot_failures = 0
    exec_failures = 0

    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        reg = await client.post("/api/v1/auth/register", json={"email": email, "password": pwd})
        assert reg.status_code == 201, reg.text
        tok = (await client.post("/api/v1/auth/login", json={"email": email, "password": pwd})).json()[
            "access_token"
        ]
        headers = {"Authorization": f"Bearer {tok}"}

        async with websockets.connect(
            f"{ws_base}/api/v1/ws/vms",
            additional_headers={"Authorization": f"Bearer {tok}"},
            ping_interval=20,
            ping_timeout=20,
        ) as ws:
            await asyncio.wait_for(ws.recv(), timeout=10.0)  # consume connected event

            for idx in range(samples):
                if idx > 0 and idx % 40 == 0:
                    refreshed = await client.post(
                        "/api/v1/auth/login", json={"email": email, "password": pwd}
                    )
                    if refreshed.status_code == 200:
                        headers = {"Authorization": f"Bearer {refreshed.json()['access_token']}"}
                vm_id: str | None = None
                try:
                    t0 = time.perf_counter()
                    cr = await client.post(
                        "/api/v1/vms",
                        headers={
                            **headers,
                            "Idempotency-Key": f"hb-vm-{idx}-{secrets.token_hex(3)}",
                        },
                        json={"profile": profile, "image": image, "ttl_seconds": 120},
                    )
                    accept_elapsed = (time.perf_counter() - t0) * 1000.0
                    if cr.status_code != 202:
                        boot_failures += 1
                        continue
                    api_accept_ms.append(accept_elapsed)
                    vm_id = cr.json()["id"]

                    final_st = await _wait_vm_status(ws, client, headers, vm_id, ("ready", "failed"))
                    client_elapsed = (time.perf_counter() - t0) * 1000.0
                    detail = (await client.get(f"/api/v1/vms/{vm_id}", headers=headers)).json()
                    if final_st != "ready" or detail.get("status") != "ready":
                        boot_failures += 1
                        continue

                    client_ready_ms.append(client_elapsed)
                    req_dt = _parse_iso(detail["requested_at"])
                    if detail.get("provisioning_started_at"):
                        sched_dt = _parse_iso(detail["provisioning_started_at"])
                        scheduling_ms.append(max(0.0, (sched_dt - req_dt).total_seconds() * 1000.0))
                    if detail.get("ready_at"):
                        rdy_dt = _parse_iso(detail["ready_at"])
                        server_ready_ms.append(max(0.0, (rdy_dt - req_dt).total_seconds() * 1000.0))

                    te0 = time.perf_counter()
                    ex = await client.post(
                        f"/api/v1/vms/{vm_id}/executions",
                        headers={
                            **headers,
                            "Idempotency-Key": f"hb-ex-{idx}-{secrets.token_hex(3)}",
                        },
                        json={"command": f"python3 -c \"print({idx})\"", "timeout_seconds": 10},
                    )
                    if ex.status_code != 202:
                        exec_failures += 1
                    else:
                        exec_id = ex.json()["id"]
                        ef: dict[str, object] = {}
                        await asyncio.sleep(0.4)
                        for _ in range(80):
                            er = await client.get(f"/api/v1/executions/{exec_id}", headers=headers)
                            ef = er.json()
                            if ef.get("status") in ("succeeded", "failed", "timed_out"):
                                break
                            await asyncio.sleep(0.25)
                        exec_wall = (time.perf_counter() - te0) * 1000.0
                        if ef.get("status") == "succeeded" and ef.get("stdout") == f"{idx}\n":
                            exec_e2e_ms.append(exec_wall)
                            guest_exec_ms.append(float(ef.get("duration_ms", 0)))
                        else:
                            exec_failures += 1
                finally:
                    if vm_id is not None:
                        await client.delete(f"/api/v1/vms/{vm_id}", headers=headers)
                        await _wait_vm_status(
                            ws, client, headers, vm_id, ("stopped", "failed"), timeout_s=15.0
                        )

    return {
        "target_url": base_url,
        "profile": profile,
        "image": image,
        "samples_requested": samples,
        "api_acceptance_202_ms": _summarize(api_accept_ms, failures=boot_failures),
        "control_plane_scheduling_ms": _summarize(scheduling_ms),
        "server_provisioning_ready_ms": _summarize(server_ready_ms, failures=boot_failures),
        "client_e2e_boot_ready_ms": _summarize(client_ready_ms, failures=boot_failures),
        "client_e2e_exec_ms": _summarize(exec_e2e_ms, failures=exec_failures),
        "guest_exec_duration_ms": _summarize(guest_exec_ms, failures=exec_failures),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark deployed hybrid LightningVM platform")
    parser.add_argument("--base-url", default="https://lightningvm.duckdns.org")
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--profile", default="small")
    parser.add_argument("--image", default="python-slim-v1")
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    result = asyncio.run(
        run_hybrid_benchmark(args.base_url.rstrip("/"), args.samples, args.profile, args.image)
    )
    text = json.dumps(result, indent=2)
    print(text)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
