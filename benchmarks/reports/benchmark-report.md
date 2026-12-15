# LightningVM Performance Benchmark Report

> Recorded honestly against real `/dev/kvm` + Firecracker `v1.18.0` (in WSL2 Ubuntu 24.04) and the FastAPI Control Plane + PostgreSQL 16 + Redis 7 prewarmed pool. Cold boot, prewarmed checkout, and snapshot restore are measured and reported separately.

---

## 1. Test Environment

- **Compute Host (Real KVM):** `Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.39`, 16 vCPUs (`HP-Omen`)
- **Hypervisor:** `Firecracker v1.18.0` over `/dev/kvm` and `/dev/vhost-vsock`
- **Guest Image:** `python-slim-v1:1.0.0` (Linux `vmlinux-6.1.155`, Alpine Linux + Python 3.12 + `guest_agent.py` over `AF_VSOCK` port `5050`)
- **Profile:** `small` (`1 vCPU`, `256 MiB RAM`)
- **Benchmark Scripts:**
  - [`benchmarks/scripts/benchmark_kvm_firecracker.py`](../scripts/benchmark_kvm_firecracker.py)
  - [`benchmarks/scripts/benchmark_control_plane_pool.py`](../scripts/benchmark_control_plane_pool.py)
- **Raw JSON Outputs:**
  - [`benchmarks/reports/kvm-firecracker-results.json`](kvm-firecracker-results.json)
  - [`benchmarks/reports/control-plane-pool-results.json`](control-plane-pool-results.json)

---

## 2. Measured Latency Summary

| Mode / Operation | Samples | Failures | Min (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) | Meets <500ms Ready Target? |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Firecracker `/dev/kvm` Cold Boot to Vsock Ready** | 100 | 0 | 1394.99 | **1498.34** | **2068.81** | 2283.10 | 2298.66 | **No** (WSL2 KVM + Alpine boot) |
| **Control Plane Prewarmed Pool Checkout (`POST /api/v1/vms` -> `ready`)** | 100 | 0 | 21.60 | **33.78** | **55.89** | 73.50 | 76.85 | **Yes** (PostgreSQL `SKIP LOCKED` + Redis) |
| **Firecracker `/snapshot/load` + Resume (Experimental)** | 24* | 1 | 21.99 | **25.69** | **30.67** | 34.69 | 35.78 | Experimental VMM resume only |
| **Guest Command Exec over `AF_VSOCK` (`python3 -c "print('bench')"`)** | 100 | 0 | 14.68 | **19.51** | **30.67** | 52.88 | 608.19 | N/A (execution latency) |
| **Firecracker VM Stop & Cleanup (`DELETE`)** | 100 | 0 | 43.88 | **76.79** | **83.25** | 84.71 | 85.96 | N/A (teardown latency) |
| **Control Plane Cold API Acceptance Only (`POST /api/v1/vms` -> `queued`)** | 100 | 0 | 20.22 | 26.19 | 34.08 | 57.42 | 89.58 | API accept only (excludes boot) |

\*Snapshot restore note: `snapshot_create_ms` took `460.53 ms` (1 full `256 MiB` memory + vmstate snapshot). Out of 25 Firecracker `/snapshot/load` attempts, 24 resumed cleanly (`p50 = 25.69 ms`, `p95 = 30.67 ms`) and 1 failed, confirming why snapshot-based multi-tenant cloning requires overlay/CoW drives and unique CID rewiring before replacing prewarmed pooling.

---

## 3. Analysis & Conclusions

1. **Cold Boot Does Not Meet 500 ms Under Current Conditions:** Full cold boot on nested WSL2 `/dev/kvm` (`1498.34 ms` p50, `2068.81 ms` p95) is dominated by per-VM rootfs copy, kernel initialization, and Alpine user-space init before `guest_agent.py` binds `AF_VSOCK` port `5050`.
2. **Prewarmed Pool Meets the <500 ms Objective Reliably:** Claiming an already-booted microVM from `prewarmed_vms` via `SELECT ... FOR UPDATE SKIP LOCKED` reduces end-to-end API provisioning latency to `33.78 ms` p50 (`55.89 ms` p95) over 100 real PostgreSQL/Redis requests, while background replenisher workers absorb cold-boot latency asynchronously.
3. **Guest Execution Speed:** Once ready, running Python workloads over `AF_VSOCK` completes in `19.51 ms` p50 (`30.67 ms` p95) with bounded process-group isolation and clean `~77 ms` teardown.
